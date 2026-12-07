#!/bin/sh
# Re-add the Mali-G78 to Mesa's model table after packages change /usr/lib (a Mesa upgrade)
[ -x /usr/libexec/s21/t2s-mesa-g78.py ] && python3 -I /usr/libexec/s21/t2s-mesa-g78.py --quiet
exit 0
