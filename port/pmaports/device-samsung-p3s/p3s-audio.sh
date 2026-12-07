#!/bin/sh
# Galaxy S21 Ultra (p3s) audio bring-up (from the S21+ t2s-audio script): ABOX DSP + VTS + cs35l41 amps.
#
# The base DTB ships abox and vts disabled, and the DTB plus the audio drivers live in
# vendor_boot/initramfs, so the devices are created at runtime (t2s_dt_enable).
# Guard: if a previous bring-up never finished (hang or crash), audio is switched off
# (P3S_AUDIO=no in /etc/conf.d/p3s-audio) instead of hanging every boot.
ST=/var/lib/p3s-audio
CONF=/etc/conf.d/p3s-audio
log() { echo "p3s-audio: $*" > /dev/kmsg; }
mkdir -p $ST
if [ -e $ST/inprogress ]; then
	mv $ST/inprogress $ST/failed-$(date +%Y%m%d-%H%M%S)
	sed -i 's/^P3S_AUDIO=.*/P3S_AUDIO=no/' $CONF
	sync
	log "previous run did not finish: disabled (see $CONF)"
	exit 1
fi
touch $ST/inprogress; sync
log "start"

# Stock unbound_prince (initramfs copy) uses freed dai_link memory after a deferred
# probe and panics in snd_soc_bind_card: reload the fixed one before anything binds.
rmmod unbound_prince 2>/dev/null; modprobe unbound_prince
# DisplayPort audio DMA: blacklisted for boot ordering (needs dpu), the card needs it
modprobe snd_soc_dp_dma
sleep 2
# VTS: an unpatched VTS mailbox (initramfs) reads INTMR while mapping vts IRQs,
# which SErrors with pd-vts off: hold the domain on meanwhile.
PDV=/sys/bus/platform/devices/dbgdev-pd-vts/power/control
[ -e $PDV ] && echo on > $PDV
modprobe t2s_dt_enable nodes=/vts@0x15510000
[ -e $PDV ] && echo auto > $PDV
sleep 2
rmmod t2s_dt_enable
# Deadlock guard (abox-ctl-deadlock): the first ABOX runtime resume adds the "changable"
# ext-bin controls with snd_ctl_add(), which takes the sound card's controls rwsem for
# writing. If anything writes an ALSA control (PulseAudio, WirePlumber, alsactl restore)
# while ABOX is still runtime-suspended, the ctl write holds that rwsem for reading, wakes
# ABOX, and the resume deadlocks against it (D-state pulseaudio, frozen desktop session). So hold back
# udev events - the only way userspace learns about the new card - until the first resume
# has been done from here, with nothing else touching the card.
udevadm control --stop-exec-queue
trap 'udevadm control --start-exec-queue' EXIT
modprobe t2s_dt_enable nodes=/abox@18c50000
log "abox and vts created (udev held)"

# abox_enable() runs inside the abox probe, before its abox-core children (which own
# the calliope firmware) exist: nothing is downloaded, the DSP never boots and a max
# CPU-gear QoS request keeps abox runtime-active forever. The driver's own failsafe
# reset clears it, abox suspends, and the next resume downloads and boots the DSP.
A=/sys/bus/platform/devices/18c50000.abox
for i in $(seq 1 20); do grep -q UnboundPrince /proc/asound/cards && break; sleep 1; done
sleep 2
if [ -z "$(tr -d ' \n' < $A/calliope_version 2>/dev/null)" ]; then
	echo FAILSAFE > $A/calliope_cmd; sleep 1
	echo CALLIOPE > $A/reset; sleep 2
	echo on > $A/power/control; sleep 2
	echo auto > $A/power/control
fi
# One runtime resume from here (no ctl lock held): adds the ext-bin controls once.
# Later resumes (under a ctl write) no longer call snd_ctl_add().
echo on > $A/power/control
for i in 1 2 3 4 5 6 7 8 9 10; do
	[ "$(cat $A/power/runtime_status 2>/dev/null)" = active ] && break
	sleep 1
done
sleep 1
echo auto > $A/power/control
log "calliope: $(tr -d ' \n' < $A/calliope_version 2>/dev/null)"
udevadm control --start-exec-queue
trap - EXIT
log "udev released"
rm -f $ST/inprogress; sync
log "bring-up finished"
