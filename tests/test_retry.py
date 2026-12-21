from mailer.providers.retry import retry_call


def test_retry_call_retries_then_succeeds():
    calls = {'n': 0}
    sleeps = []

    def fn():
        calls['n'] += 1
        if calls['n'] < 3:
            raise TimeoutError('temp')
        return 'ok'

    out = retry_call(fn, max_retries=5, base_seconds=0.1, max_seconds=1.0, is_retryable=lambda e: isinstance(e, TimeoutError), sleep=sleeps.append, rand=lambda: 0.0)
    assert out == 'ok'
    assert calls['n'] == 3
    assert len(sleeps) == 2


def test_retry_call_does_not_retry_non_retryable():
    calls = {'n': 0}

    def fn():
        calls['n'] += 1
        raise ValueError('bad')

    try:
        retry_call(fn, max_retries=5, base_seconds=0.1, max_seconds=1.0, is_retryable=lambda e: False, sleep=lambda _: None, rand=lambda: 0.0)
    except ValueError:
        pass
    else:
        raise AssertionError('expected ValueError')
    assert calls['n'] == 1
