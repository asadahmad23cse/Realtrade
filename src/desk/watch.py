"""
Tells the person about problems of the signal desk when nobody is watching.

Alerts are Windows notifications on this computer. Nothing is sent anywhere. The record's copies are in continuity.py.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)
PATIENCE = timedelta(hours=2)  # late prices are normal in the evening, so a failing scan is told only after this
AGAIN = timedelta(hours=24)


def notify(title: str, text: str) -> None:
    from plyer import notification  # type: ignore[import]

    notification.notify(title=title[:60], message=text[:240], app_name="TradeVex", timeout=10)


class Watch:
    def __init__(self, desk, tell=notify):
        self.desk, self.tell = desk, tell
        self._told: dict[str, datetime] = {}
        self._since: datetime | None = None

    def look(self) -> None:
        """After every run of the desk. Nothing here may stop the desk."""
        now = self.desk.now()
        if not self.desk.state.get("blocked"):
            self.desk.copy()
        self._since = (self._since or now) if self.desk.state["problem"] else None
        for alert in self.desk.alerts():
            late = alert["text"] == self.desk.LATE and now - self._since < PATIENCE
            if late or now - self._told.get(alert["text"], now - AGAIN) < AGAIN:
                continue
            self._told[alert["text"]] = now
            try:
                self.tell(f"TradeVex: {alert['text']}", alert["detail"])
            except Exception as error:  # a missing notification must not stop the desk
                logger.warning("The alert wasn't shown (%s): %s", type(error).__name__, alert["text"])
