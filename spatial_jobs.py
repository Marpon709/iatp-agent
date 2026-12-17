"""Short-lived Agent job envelopes for browser polling."""
import asyncio
import threading
import time
from uuid import uuid4

from spatial_workflow import run_spatial

JOBS = {}
LOCK = threading.Lock()


def submit(text, slots):
    with LOCK:
        now = time.monotonic()
        for key, job in list(JOBS.items()):
            if job["status"] != "running" and now - job["finished_at"] > 900:
                del JOBS[key]
        if sum(job["status"] == "running" for job in JOBS.values()) >= 2:
            raise RuntimeError("已有两个空间任务正在运行，请等待当前计算结束。")
        if len(JOBS) >= 16:
            oldest_finished = next(key for key, job in JOBS.items() if job["status"] != "running")
            del JOBS[oldest_finished]
        job_id = uuid4().hex
        JOBS[job_id] = {"status": "running", "stage": "检查本轮规划参数"}

    def update(**values):
        with LOCK:
            JOBS[job_id].update(values)

    def execute():
        try:
            result = asyncio.run(run_spatial(text, slots, update))
        except Exception as error:
            # Provider failures can contain a request URL. Expose only the class.
            update(status="failed", stage="空间任务执行失败", error=type(error).__name__,
                   finished_at=time.monotonic())
            return
        failed = result.get("failed", False)
        update(status="failed" if failed else "completed", stage="未完成" if failed else "已返回结果",
               result=result, finished_at=time.monotonic())

    threading.Thread(target=execute, daemon=True).start()
    return job_id


def status(job_id):
    with LOCK:
        job = JOBS.get(job_id)
        return {key: value for key, value in job.items() if key != "finished_at"} if job else None
