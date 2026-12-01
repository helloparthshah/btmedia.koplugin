"""Runs a Lua test with LuaJIT (lupa), giving it a tiny TCP client as `socket`
(KOReader has LuaSocket; lupa doesn't) and SLEEP(). Starts the service in
demo mode first (on the host's Python + Bumble).

  python tests/run_lua.py tests/test_ui.lua
"""

import os
import socket
import subprocess
import sys
import tempfile
import time

try:
    from lupa import luajit21 as lupa  # KOReader runs LuaJIT
except ImportError:
    import lupa

PORT = 47397
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


class Tcp:
    def __init__(self):
        self.s = None
        self.f = None
        self.timeout = 1

    def settimeout(self, t):
        self.timeout = t

    def connect(self, host, port):
        try:
            self.s = socket.create_connection((host, int(port)), timeout=self.timeout)
            self.f = self.s.makefile("rw")
            return 1
        except OSError as e:
            return None, str(e)

    def send(self, data):
        self.f.write(data)
        self.f.flush()
        return len(data)

    def receive(self, pattern):
        line = self.f.readline()
        return line.rstrip("\n") if line else (None, "closed")

    def close(self):
        if self.s:
            self.s.close()


def main():
    data = tempfile.mkdtemp()
    service = subprocess.Popen([sys.executable, os.path.join(ROOT, "daemon", "main.py"), "--demo",
                                "--port", str(PORT), "--data-dir", data, "--log", os.path.join(data, "log.txt")])
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", PORT), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        rt = lupa.LuaRuntime(unpack_returned_tuples=True)
        g = rt.globals()
        tcp_factory = rt.eval("function(make) return { tcp = function() local t = make()"
                              " return { settimeout = function(_, x) t.settimeout(x) end,"
                              " connect = function(_, h, p) return t.connect(h, p) end,"
                              " send = function(_, d) return t.send(d) end,"
                              " receive = function(_, p) return t.receive(p) end,"
                              " close = function() t.close() end } end } end")
        g.SOCKET = tcp_factory(Tcp)
        g.SLEEP = time.sleep
        g.arg = rt.table(str(PORT))
        os.chdir(ROOT)
        rt.execute(open(sys.argv[1]).read())
    finally:
        service.terminate()
        service.wait(10)


if __name__ == "__main__":
    main()
