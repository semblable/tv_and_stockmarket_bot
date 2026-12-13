from typing import Any, Dict, List, Optional


class PowerOutagesMixin:
    def add_power_outage_subscription(
        self,
        user_id: int,
        street_query: str,
        street_key: str,
        lead_minutes: int = 60,
        city: str = "Katowice",
        house_number: str = "",
    ) -> bool:
        """Add or update a user's power outage subscription for a street (+ optional house number) or '*'."""
        user_id_str = str(user_id)
        hn_str = str(house_number or "")
        query = """
        INSERT INTO power_outage_subscriptions (user_id, city, street_query, street_key, house_number, lead_minutes)
        VALUES (:user_id, :city, :street_query, :street_key, :house_number, :lead_minutes)
        ON CONFLICT(user_id, city, street_key, house_number) DO UPDATE SET
            street_query = :street_query,
            lead_minutes = :lead_minutes
        """
        params = {
            "user_id": user_id_str,
            "city": city,
            "street_query": street_query,
            "street_key": street_key,
            "house_number": hn_str,
            "lead_minutes": int(lead_minutes),
        }
        return bool(self._execute_query(query, params, commit=True))

    def remove_power_outage_subscription(
        self,
        user_id: int,
        street_key: str,
        city: str = "Katowice",
        house_number: str = "",
    ) -> bool:
        """Remove a specific power outage subscription. Returns True if a subscription existed and was removed."""
        user_id_str = str(user_id)
        hn_str = str(house_number or "")
        exists = self._execute_query(
            """
            SELECT id FROM power_outage_subscriptions
            WHERE user_id = :user_id AND city = :city AND street_key = :street_key AND house_number = :house_number
            """,
            {"user_id": user_id_str, "city": city, "street_key": street_key, "house_number": hn_str},
            fetch_one=True,
        )
        if not exists and hn_str == "" and street_key != "*":
            matches = self._execute_query(
                """
                SELECT id, house_number FROM power_outage_subscriptions
                WHERE user_id = :user_id AND city = :city AND street_key = :street_key
                """,
                {"user_id": user_id_str, "city": city, "street_key": street_key},
                fetch_all=True,
            )
            if isinstance(matches, list) and len(matches) == 1:
                hn_str = str(matches[0].get("house_number") or "")
                exists = matches[0]

        if not exists:
            return False

        deleted = bool(
            self._execute_query(
                """
                DELETE FROM power_outage_subscriptions
                WHERE user_id = :user_id AND city = :city AND street_key = :street_key AND house_number = :house_number
                """,
                {"user_id": user_id_str, "city": city, "street_key": street_key, "house_number": hn_str},
                commit=True,
            )
        )
        if deleted:
            remaining = self._execute_query(
                "SELECT id FROM power_outage_subscriptions WHERE user_id = :user_id LIMIT 1",
                {"user_id": user_id_str},
                fetch_one=True,
            )
            if not remaining:
                self._execute_query(
                    "DELETE FROM power_outage_notifications WHERE user_id = :user_id",
                    {"user_id": user_id_str},
                    commit=True,
                )
        return deleted

    def clear_power_outage_subscriptions(
        self,
        user_id: int,
        city: str = "Katowice",
    ) -> int:
        """Remove all power outage subscriptions for a user in a city and return the removed count."""
        user_id_str = str(user_id)
        rows = self._execute_query(
            "SELECT id FROM power_outage_subscriptions WHERE user_id = :user_id AND city = :city",
            {"user_id": user_id_str, "city": city},
            fetch_all=True,
        )
        count = len(rows or [])
        if count == 0:
            return 0

        ok = self._execute_query(
            "DELETE FROM power_outage_subscriptions WHERE user_id = :user_id AND city = :city",
            {"user_id": user_id_str, "city": city},
            commit=True,
        )
        if not ok:
            return 0

        remaining = self._execute_query(
            "SELECT id FROM power_outage_subscriptions WHERE user_id = :user_id LIMIT 1",
            {"user_id": user_id_str},
            fetch_one=True,
        )
        if not remaining:
            self._execute_query(
                "DELETE FROM power_outage_notifications WHERE user_id = :user_id",
                {"user_id": user_id_str},
                commit=True,
            )
        return count

    def get_user_power_outage_subscriptions(
        self,
        user_id: int,
        city: str = "Katowice",
    ) -> List[Dict[str, Any]]:
        """List all power outage subscriptions for a user."""
        user_id_str = str(user_id)
        query = """
        SELECT id, user_id, city, street_query, street_key, house_number, lead_minutes, created_at
        FROM power_outage_subscriptions
        WHERE user_id = :user_id AND city = :city
        ORDER BY (street_key = '*') DESC, street_query ASC, house_number ASC
        """
        rows = self._execute_query(query, {"user_id": user_id_str, "city": city}, fetch_all=True)
        return rows if isinstance(rows, list) else []

    def get_all_power_outage_subscriptions(
        self,
        city: str = "Katowice",
    ) -> List[Dict[str, Any]]:
        """List all power outage subscriptions across all users for a city."""
        query = """
        SELECT id, user_id, city, street_query, street_key, house_number, lead_minutes, created_at
        FROM power_outage_subscriptions
        WHERE city = :city
        ORDER BY user_id ASC, id ASC
        """
        rows = self._execute_query(query, {"city": city}, fetch_all=True)
        return rows if isinstance(rows, list) else []

    def get_power_outage_notification_state(
        self,
        user_id: int,
        outage_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Get notification delivery state for a (user_id, outage_id) pair."""
        user_id_str = str(user_id)
        query = """
        SELECT user_id, outage_id, content_hash, reminded_start_at, last_end_at, updated_at
        FROM power_outage_notifications
        WHERE user_id = :user_id AND outage_id = :outage_id
        """
        return self._execute_query(
            query,
            {"user_id": user_id_str, "outage_id": str(outage_id)},
            fetch_one=True,
        )

    def upsert_power_outage_notification_state(
        self,
        user_id: int,
        outage_id: str,
        content_hash: str,
        reminded_start_at: Optional[str],
        last_end_at: Optional[str],
    ) -> bool:
        """Create or update notification delivery state for a (user_id, outage_id) pair."""
        user_id_str = str(user_id)
        query = """
        INSERT INTO power_outage_notifications (
            user_id, outage_id, content_hash, reminded_start_at, last_end_at, updated_at
        )
        VALUES (
            :user_id, :outage_id, :content_hash, :reminded_start_at, :last_end_at, CURRENT_TIMESTAMP
        )
        ON CONFLICT(user_id, outage_id) DO UPDATE SET
            content_hash = :content_hash,
            reminded_start_at = :reminded_start_at,
            last_end_at = :last_end_at,
            updated_at = CURRENT_TIMESTAMP
        """
        params = {
            "user_id": user_id_str,
            "outage_id": str(outage_id),
            "content_hash": str(content_hash),
            "reminded_start_at": reminded_start_at,
            "last_end_at": last_end_at,
        }
        return bool(self._execute_query(query, params, commit=True))

    def prune_expired_power_outage_notifications(self, cutoff_utc_str: str) -> bool:
        """Delete expired notification records (or undated records older than cutoff_utc_str)."""
        query = """
        DELETE FROM power_outage_notifications
        WHERE (last_end_at IS NOT NULL AND last_end_at < :cutoff)
           OR (last_end_at IS NULL AND updated_at < :cutoff)
        """
        return bool(self._execute_query(query, {"cutoff": cutoff_utc_str}, commit=True))
