"""Background workers for the dashboard and the pipeline.

* render: re-renders after an edit (one at a time, so the PC stays usable)
* post:   uploads to Facebook + Instagram (one at a time; takes minutes,
          so it never blocks the clip pipeline or the dashboard)
"""
from concurrent.futures import ThreadPoolExecutor

from .hub import hub

render = ThreadPoolExecutor(max_workers=1, thread_name_prefix="render")
post = ThreadPoolExecutor(max_workers=3, thread_name_prefix="post")
vod = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vod")


def _safe(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except Exception as e:        # a worker must never die silently
        hub.log(f"background job failed: {e}", "", "error")


def submit_render(fn, *args, **kw):
    render.submit(_safe, fn, *args, **kw)


def submit_post(fn, *args, **kw):
    post.submit(_safe, fn, *args, **kw)


def submit_vod(fn, *args, **kw):
    vod.submit(_safe, fn, *args, **kw)
