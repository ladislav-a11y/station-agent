from station_agent.adapters.log4om_grid import GridSnapshot, Log4OMGridSource


def snap(rows):
    return GridSnapshot(status="ok", observed_candidates=tuple(range(rows)))


def source(*results):
    src = Log4OMGridSource()
    src.retry_delay = 0
    queue = list(results)
    src._read_once = lambda: queue.pop(0)
    return src, queue


def test_transient_empty_or_error_read_is_replaced():
    src, _ = source(snap(40), snap(0), snap(41), GridSnapshot(status="error"), snap(39))
    assert [len(src.fetch().observed_candidates) for _ in range(3)] == [40, 41, 39]


def test_real_shrink_is_accepted_after_retries():
    src, queue = source(snap(40), snap(3), snap(3), snap(3), snap(3))
    src.fetch()
    assert len(src.fetch().observed_candidates) == 3
    assert len(src.fetch().observed_candidates) == 3
    assert not queue


def test_pause_is_not_retried():
    src, queue = source(snap(40), GridSnapshot(status="paused"))
    src.fetch()
    assert src.fetch().status == "paused"
    assert not queue
