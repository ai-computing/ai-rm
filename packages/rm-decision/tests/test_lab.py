from unittest.mock import Mock

import pytest

from examples import lab


def test_lab_refuses_occupied_port(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    sock = Mock()
    sock.bind.side_effect = OSError("occupied")
    monkeypatch.setattr(lab.socket, "socket", lambda: Context(sock))
    launcher = Mock()
    monkeypatch.setattr(lab.subprocess, "Popen", launcher)
    with pytest.raises(OSError):
        lab.main()
    launcher.assert_not_called()


def configure(monkeypatch, tmp_path):
    for key, value in dict(MODEL_ID="demo", MODEL_DIR=str(tmp_path), SPEED="1000", SLO_MS="200").items():
        monkeypatch.setenv(key, value)


class Context:
    def __init__(self, sock):
        self.sock = sock

    def __enter__(self):
        return self.sock

    def __exit__(self, *args):
        pass


@pytest.mark.parametrize("healthy", [True, False])
def test_supervised_children_only(monkeypatch, tmp_path, healthy):
    configure(monkeypatch, tmp_path)
    monkeypatch.setattr(lab.socket, "socket", lambda: Context(Mock()))
    monkeypatch.setattr(lab, "ready", lambda port, alias: healthy)
    processes = [Mock(), Mock(), Mock(returncode=0)]
    for proc in processes:
        proc.poll.return_value = None
    processes[2].poll.return_value = 0
    launch = Mock(side_effect=processes)
    monkeypatch.setattr(lab.subprocess, "Popen", launch)
    if healthy:
        assert lab.main() == 0
        assert [c.args[0][-1] for c in launch.call_args_list] == ["serve0", "serve1", "auto"]
    else:
        processes[0].poll.return_value = 1
        with pytest.raises(SystemExit):
            lab.main()
        assert launch.call_count == 2
    processes[1].terminate.assert_called_once()
