#!/bin/sh
# Hand the Mali-G78 from Samsung's kbase driver to Panfrost (from the S21+ t2s-gpu service).
# Falls back to kbase if Panfrost does not bind. Run as root.
DEV=18500000.mali
PDEV=/sys/bus/platform/devices/$DEV
G3D_TRIP_MIN_MC=87000     # vendor sets an active G3D trip too low for sustained rendering

raise_g3d_trip() {
	for zone in /sys/class/thermal/thermal_zone*; do
		[ "$(cat "$zone/type" 2>/dev/null)" = G3D ] || continue
		[ "$(cat "$zone/trip_point_1_type" 2>/dev/null)" = active ] || continue
		[ "$(cat "$zone/trip_point_1_temp")" -lt $G3D_TRIP_MIN_MC ] && echo $G3D_TRIP_MIN_MC > "$zone/trip_point_1_temp"
	done
}

back_to_kbase() {
	echo > "$PDEV/driver_override"
	[ -e /sys/bus/platform/drivers/mali/$DEV ] || echo $DEV > /sys/bus/platform/drivers/mali/bind
}

[ -e /sys/bus/platform/drivers/panfrost/$DEV ] && { echo "already on panfrost"; exit 0; }
[ -e "$PDEV" ] || { echo "no $DEV"; exit 1; }
raise_g3d_trip
modprobe gpu-sched || { echo "gpu-sched missing"; exit 1; }
if [ -e /sys/bus/platform/drivers/mali/$DEV ]; then
	echo $DEV > /sys/bus/platform/drivers/mali/unbind || { echo "could not unbind kbase"; exit 1; }
fi
echo panfrost > "$PDEV/driver_override"
modprobe panfrost
[ -e /sys/bus/platform/drivers/panfrost/$DEV ] || echo $DEV > /sys/bus/platform/drivers/panfrost/bind 2>/dev/null
if [ -e /sys/bus/platform/drivers/panfrost/$DEV ]; then
	echo "panfrost bound"
	exit 0
fi
back_to_kbase
echo "panfrost did not bind; GPU returned to kbase"
exit 1
