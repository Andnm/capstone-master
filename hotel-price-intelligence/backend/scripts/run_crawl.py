# One-shot CLI that drains queued crawl items with a crawl worker
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.config import settings
from app.database.repositories import CrawlRunRepository
from app.scraper.job_runner import drain_queue

run_repo = CrawlRunRepository()


def main():
    run_repo.recover_stale_running()

    if not run_repo.has_running():
        if not run_repo.has_queued():
            if os.path.exists(settings.DEFAULT_HOTEL_LIST_PATH):
                run_repo.create(
                    trigger_type='scheduled',
                    source_file=None,
                    lead_time_buckets=settings.DEFAULT_LEAD_TIME_BUCKETS,
                    total=0,
                )
            else:
                print(f"[run_crawl] Không thấy {settings.DEFAULT_HOTEL_LIST_PATH}, bỏ qua tạo job scheduled.")

    drain_queue()
    print("[run_crawl] Hàng đợi đã xử lý xong, không còn job 'queued'.")


if __name__ == "__main__":
    main()
