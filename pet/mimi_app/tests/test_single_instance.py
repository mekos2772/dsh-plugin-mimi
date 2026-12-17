"""桌宠单实例：不接管仍在运行的 Mimi，回收残留套接字，并等待正在退出的旧进程。"""
from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "src"))

try:
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtWidgets import QApplication

    from mimi_pet.qt_app import _claim_instance
except ImportError:
    QLocalServer = None


@unittest.skipIf(QLocalServer is None or os.name == "nt", "需要 PySide6 和 Unix 本地套接字")
class SingleInstanceTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        # macOS limits socket paths to 104 bytes, so avoid the long per-user TMPDIR.
        self.dir = tempfile.mkdtemp(dir="/tmp" if os.path.isdir("/tmp") else None)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.key = os.path.join(self.dir, "mimi.sock")
        self.server = QLocalServer()
        self.addCleanup(self.server.close)

    def _raw_listener(self) -> socket.socket:
        raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        raw.bind(self.key)
        raw.listen(8)
        return raw

    def test_live_owner_is_kept_until_it_closes(self):
        owner = QLocalServer()
        self.assertTrue(owner.listen(self.key))
        self.assertFalse(_claim_instance(self.server, self.key))
        self.assertTrue(owner.isListening())
        owner.close()
        self.assertTrue(_claim_instance(self.server, self.key))

    def test_stale_socket_left_by_a_crash_is_reclaimed(self):
        self._raw_listener().close()  # the file stays behind, nobody answers
        self.assertTrue(os.path.exists(self.key))
        self.assertTrue(_claim_instance(self.server, self.key))

    def test_plugin_restart_waits_for_the_exiting_pet(self):
        raw = self._raw_listener()
        self.assertFalse(_claim_instance(self.server, self.key))

        def exit_old_pet():
            raw.close()
            os.unlink(self.key)

        timer = threading.Timer(0.5, exit_old_pet)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        self.assertTrue(_claim_instance(self.server, self.key, wait_s=2.5))
        self.assertGreaterEqual(time.monotonic() - started, 0.4)


if __name__ == "__main__":
    unittest.main()
