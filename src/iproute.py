"""Run `ip` commands: setup steps must succeed, teardown steps may find things already gone."""
import subprocess

def run_checked(argv):
    done = subprocess.run(argv, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError("%s failed: %s" % (" ".join(argv[:4]), done.stderr.strip()))

def run_ignoring_errors(argv):
    subprocess.run(argv, capture_output=True)
