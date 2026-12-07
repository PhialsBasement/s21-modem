#!/usr/bin/python3 -I
"""GPU touch boost: while the touchscreen is in use (and HOLD_S after), keep the Mali's
minimum clock at its maximum, so UI animations don't render on a GPU that
simple_ondemand has clocked down between bursts. Android does the same (input booster).

  p3s-touchboost.py [--hold SECONDS]
"""
import argparse, glob, os, select, sys, time

TOUCH_NAME = "sec_touchscreen"
GPU_DEVFREQ = "/sys/class/devfreq/18500000.mali"
HOLD_S = 1.0
INPUT_EVENT_SIZE = 24                 # struct input_event on arm64


class Booster:
    """min_freq of a devfreq device: raised on touch, restored HOLD_S after the last touch."""
    def __init__(self, devfreq_dir, hold_s, clock=time.monotonic):
        self.min_path = os.path.join(devfreq_dir, "min_freq")
        freqs = sorted(int(f) for f in open(os.path.join(devfreq_dir, "available_frequencies")).read().split())
        if not freqs:
            raise ValueError("no available frequencies in %s" % devfreq_dir)
        self.low, self.high = freqs[0], freqs[-1]
        self.hold_s, self.clock = hold_s, clock
        self.release_at = None

    @property
    def boosted(self):
        return self.release_at is not None

    def on_touch(self):
        if not self.boosted:
            self._set_min(self.high)
        self.release_at = self.clock() + self.hold_s

    def timeout(self):
        """Seconds until the boost ends, or None when not boosted."""
        return None if not self.boosted else max(0.0, self.release_at - self.clock())

    def on_idle(self):
        if self.boosted and self.clock() >= self.release_at:
            self._set_min(self.low)
            self.release_at = None

    def _set_min(self, freq):
        with open(self.min_path, "w") as f:
            f.write(str(freq))


def find_touchscreen():
    for name_file in glob.glob("/sys/class/input/event*/device/name"):
        if open(name_file).read().strip() == TOUCH_NAME:
            return "/dev/input/" + name_file.split("/")[4]
    return None


def run(booster, device):
    fd = os.open(device, os.O_RDONLY)
    while True:
        ready, _, _ = select.select([fd], [], [], booster.timeout())
        if ready:
            os.read(fd, INPUT_EVENT_SIZE * 64)
            booster.on_touch()
        else:
            booster.on_idle()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hold", type=float, default=HOLD_S, help="seconds to stay boosted after the last touch")
    args = ap.parse_args()
    if not 0 < args.hold <= 10:
        sys.exit("--hold must be in (0, 10] seconds")
    device = find_touchscreen()
    if device is None:
        sys.exit("no %s input device" % TOUCH_NAME)
    try:
        booster = Booster(GPU_DEVFREQ, args.hold)
    except (OSError, ValueError) as err:
        sys.exit("GPU devfreq unusable: %s" % err)
    try:
        run(booster, device)
    finally:
        if booster.boosted:
            booster._set_min(booster.low)


if __name__ == "__main__":
    main()
