'Windows job helper behavior around console interrupts.'
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows job helper')
def test_main_terminates_child_without_traceback_on_console_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    'A console interrupt terminates the child and returns an interrupt exit code.'
    import acpbox._windows_job_child as helper
    child = Mock()
    child.stdout = SimpleNamespace(read1=Mock(return_value=b''))
    child.wait.side_effect = [KeyboardInterrupt, 0]
    kernel = Mock()
    kernel.OpenJobObjectW.return_value = 1
    kernel.AssignProcessToJobObject.return_value = 1
    kernel.GetCurrentProcess.return_value = 1
    monkeypatch.setattr(helper.ctypes, 'WinDLL', Mock(return_value=kernel))
    monkeypatch.setattr(helper.msvcrt, 'setmode', Mock())
    monkeypatch.setattr(helper.subprocess, 'Popen', Mock(return_value=child))
    monkeypatch.setattr(helper.sys, 'argv', ['helper', 'job', 'agent'])
    assert helper.main() == 130
    child.terminate.assert_called_once()
