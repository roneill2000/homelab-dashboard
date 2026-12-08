#!/usr/bin/env python3
"""Run the Python unit test suites with a non-loopback network guard.

Unit tests must never reach live LAN hosts (e.g. SearXNG :8888, Gaming PC :8095)
or external APIs (Real-Debrid, Brave, Exa, Tavily, ntfy). Loopback sockets stay
allowed for local HTTP test servers; RFC 2606 reserved test domains (.example,
.invalid, .test) fail fast without DNS; any other non-loopback connection is
blocked AND fails the test run so new leaks are caught immediately.
"""
import os
import socket
import sys
import threading
import traceback
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOOPBACK = {'127.0.0.1', '::1', 'localhost', '0.0.0.0', ''}
TEST_TLDS = ('.example', '.example.com', '.example.net', '.example.org', '.invalid', '.test')

_lock = threading.Lock()
_leaks = {}  # (host, port) -> (count, sample_stack)


def _is_loopback(addr):
    if not isinstance(addr, tuple) or len(addr) < 2:
        return True
    return str(addr[0]).lower() in LOOPBACK


def _is_reserved_test_host(host):
    h = str(host).lower().rstrip('.')
    return any(h == t.lstrip('.') or h.endswith(t) for t in TEST_TLDS)


def _record_leak(host, port):
    frames = [
        f'{os.path.relpath(fr.filename, ROOT)}:{fr.lineno}({fr.name})'
        for fr in traceback.extract_stack()
        if str(ROOT) in fr.filename and not fr.filename.endswith('run_tests.py')
    ]
    sample = ' -> '.join(frames[-4:]) or '<unknown>'
    with _lock:
        cnt, prev = _leaks.get((host, port), (0, sample))
        _leaks[(host, port)] = (cnt + 1, prev)


def install_network_guard():
    orig_create = socket.create_connection
    orig_connect = socket.socket.connect

    def guarded_create(address, *args, **kwargs):
        if not _is_loopback(address):
            host, port = str(address[0]), address[1]
            if not _is_reserved_test_host(host):
                _record_leak(host, port)
            raise OSError(f'blocked non-loopback connection to {host}:{port} during unit tests')
        return orig_create(address, *args, **kwargs)

    def guarded_connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
            host, port = str(address[0]), address[1]
            if not _is_reserved_test_host(host):
                _record_leak(host, port)
            raise OSError(f'blocked non-loopback connection to {host}:{port} during unit tests')
        return orig_connect(self, address)

    socket.create_connection = guarded_create
    socket.socket.connect = guarded_connect


def run_suite(start_dir, top_level_dir, pattern='test_*.py', verbosity=1):
    loader = unittest.TestLoader()
    suite = loader.discover(start_dir=start_dir, top_level_dir=top_level_dir, pattern=pattern)
    return unittest.TextTestRunner(verbosity=verbosity).run(suite)


def main():
    os.chdir(ROOT)
    install_network_guard()

    verbosity = 2 if ('-v' in sys.argv or '--verbose' in sys.argv) else 1
    patterns = [a for a in sys.argv[1:] if not a.startswith('-')]

    ok = True
    if patterns:
        for pat in patterns:
            res = run_suite('tests', '.', pattern=pat, verbosity=verbosity)
            ok = ok and res.wasSuccessful()
    else:
        res_main = run_suite('tests', '.', verbosity=verbosity)
        sys.path.insert(0, str(ROOT / 'syslog'))
        res_syslog = run_suite('syslog', 'syslog', verbosity=verbosity)
        ok = res_main.wasSuccessful() and res_syslog.wasSuccessful()

    if _leaks:
        print('\nFAIL: unit tests attempted non-loopback network connections:', file=sys.stderr)
        for (host, port), (count, sample) in sorted(_leaks.items()):
            print(f'  {host}:{port} (x{count}) via {sample}', file=sys.stderr)
        return 1

    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
