from datetime import datetime, timedelta
import logging
import os
import re


class DailyNamedFileHandler(logging.FileHandler):
    """
    Daily rotating file handler that writes directly to `YYYY-MM-DD_<log_name>.log`
    inside `log_dir` and deletes matching log files older than `retention_days`
    whenever a new daily log file is created.
    """

    def __init__(self, log_dir, log_name, retention_days=30, encoding="utf-8", delay=False):
        self.log_dir = str(log_dir)
        self.log_name = str(log_name)
        self.retention_days = int(retention_days)
        os.makedirs(self.log_dir, exist_ok=True)
        self.current_date = self._today_str()
        filename = self._filename_for_date(self.current_date)
        super().__init__(filename, mode="a", encoding=encoding, delay=delay)
        self.cleanup_old_logs()

    @staticmethod
    def _today_str():
        return datetime.now().strftime("%Y-%m-%d")

    def _filename_for_date(self, date_str):
        return os.path.join(self.log_dir, f"{date_str}_{self.log_name}.log")

    def cleanup_old_logs(self):
        """Remove dated log files for this log_name that are older than retention_days."""
        if self.retention_days <= 0 or not os.path.isdir(self.log_dir):
            return
        cutoff_date = datetime.now().date() - timedelta(days=self.retention_days)
        pattern = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_{re.escape(self.log_name)}\.log$")
        try:
            for entry in os.listdir(self.log_dir):
                match = pattern.match(entry)
                if not match:
                    continue
                try:
                    file_date = datetime.strptime(match.group(1), "%Y-%m-%d").date()
                except ValueError:
                    continue
                if file_date < cutoff_date:
                    try:
                        os.remove(os.path.join(self.log_dir, entry))
                    except OSError:
                        pass
        except OSError:
            pass

    def _rollover_if_needed(self):
        today_str = self._today_str()
        if today_str != self.current_date:
            self.current_date = today_str
            self.baseFilename = os.path.abspath(self._filename_for_date(today_str))
            if self.stream:
                self.stream.close()
                self.stream = None
            if not self.delay:
                self.stream = self._open()
            self.cleanup_old_logs()

    def emit(self, record):
        self.acquire()
        try:
            self._rollover_if_needed()
            super().emit(record)
        finally:
            self.release()


def log_payment_event(event, level="INFO", exc_info=False, **details):
    """Write a structured payment event to the payment logger (and error logger on failures)."""
    payment_logger = logging.getLogger("payment")
    parts = [f"{k}={details[k]!r}" for k in sorted(details.keys()) if details[k] is not None]
    detail_str = " ".join(parts)
    message = f"[{event}] {detail_str}".strip()

    lvl = getattr(logging, str(level).upper(), logging.INFO)
    payment_logger.log(lvl, message, exc_info=exc_info)
