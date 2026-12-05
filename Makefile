# s21-modem: install layout used by the OpenRC services (paths are fixed in dist/openrc/s21.confd).
PREFIX   ?= /usr
LIBDIR   := $(PREFIX)/lib/s21
CLIENT   := $(LIBDIR)/client
PYTHON   ?= python3

.PHONY: all check install

all:

check:
	@failed=0; for t in tests/test_*.py; do \
		out=$$(cd tests && PYTHONPATH=../src $(PYTHON) $$(basename $$t) 2>&1 | tail -1); \
		echo "$$out" | grep -qE " 0 failed$$|^([0-9]+)/\1 passed$$" || { echo "FAIL $$t: $$out"; failed=1; }; \
	done; \
	[ $$failed = 0 ] && echo "all test suites passed"

install:
	install -d $(DESTDIR)$(CLIENT)/mmbridge/introspection
	install -m644 src/*.py src/apns-conf.xml $(DESTDIR)$(CLIENT)/
	install -m644 src/mmbridge/*.py $(DESTDIR)$(CLIENT)/mmbridge/
	install -m644 src/mmbridge/introspection/*.xml $(DESTDIR)$(CLIENT)/mmbridge/introspection/
	install -Dm755 dist/s21-modem-stack $(DESTDIR)$(LIBDIR)/s21-modem-stack
	install -Dm755 dist/openrc/s21-modem.initd $(DESTDIR)/etc/init.d/s21-modem
	install -Dm755 dist/openrc/s21-mmbridge.initd $(DESTDIR)/etc/init.d/s21-mmbridge
	install -Dm644 dist/openrc/s21.confd $(DESTDIR)/etc/conf.d/s21-modem
	install -Dm644 dist/openrc/s21.confd $(DESTDIR)/etc/conf.d/s21-mmbridge
	# copied to /usr/local by the package's post-install: it must outrank ModemManager's own activation file
	install -Dm644 dist/dbus/org.freedesktop.ModemManager1.service \
		$(DESTDIR)$(PREFIX)/share/s21/org.freedesktop.ModemManager1.service
	install -Dm600 dist/networkmanager/s21-mobile-data.nmconnection \
		$(DESTDIR)/etc/NetworkManager/system-connections/s21-mobile-data.nmconnection
	# pmOS's firewall drops new inbound connections: incoming SMS and calls arrive that way
	install -Dm644 dist/nftables/60_ims.nft $(DESTDIR)/etc/nftables.d/60_ims.nft
