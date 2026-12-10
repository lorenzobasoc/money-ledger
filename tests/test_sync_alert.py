from expenses.notion_sync import run


def test_alert_once_per_failure_streak(tmp_path, monkeypatch):
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'test-secret')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
    sent, flag = [], tmp_path / 'sync.failed'
    client = lambda base: lambda method, path, payload: sent.append(payload)

    run.alert_failure(flag, 'login scaduto', client=client)
    run.alert_failure(flag, 'login scaduto', client=client)

    assert len(sent) == 1
    assert sent[0]['chat_id'] == '42' and 'login scaduto' in sent[0]['text']


def test_failed_send_is_retried_and_hides_token(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'test-secret')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
    flag = tmp_path / 'sync.failed'

    def client(base):
        def request(*args):
            raise RuntimeError(f'HTTP 500: {base}')
        return request

    run.alert_failure(flag, 'errore', client=client)

    assert not flag.exists()
    assert 'test-secret' not in caplog.text
