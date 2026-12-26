import socket

import pytest

from app import main as web


def test_a_second_claim_is_refused_while_the_first_is_held(monkeypatch):
    """21 Dec: a second `python -m app.main` was alive next to the one serving port 8080."""
    if web.sys.platform != "win32":
        pytest.skip("the single-instance lock is a Windows mutex")
    monkeypatch.setattr(web, "_INSTANCE_MUTEX", None)
    monkeypatch.setattr(web.settings, "port", 59989)          # a name of its own: a real Line may be running here
    assert web._claim_instance(wait_s=0.2) is True
    assert web._claim_instance(wait_s=0.2) is False          # the handle this process already holds


def test_a_port_another_program_serves_is_detected(monkeypatch):
    with socket.socket() as served:
        served.bind(("127.0.0.1", 0))
        served.listen(16)                 # a probe takes a slot until something accepts it
        port = served.getsockname()[1]
        monkeypatch.setattr(web.settings, "port", port)
        assert web._port_in_use(wait_s=0.2) is True
    assert web._port_in_use(wait_s=0.2) is False             # nothing serves it any more


def test_the_refusal_is_one_plain_sentence(monkeypatch, capsys):
    monkeypatch.setattr(web, "_claim_instance", lambda *a, **k: False)
    with pytest.raises(SystemExit):
        web._refuse_second_copy()
    said = capsys.readouterr().err
    assert "Line is already running on this PC" in said and "did not start" in said
    assert "app2/" in said
