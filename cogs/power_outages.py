import logging
from datetime import datetime, time, timedelta
from typing import Any, Dict, List, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from api_clients import tauron_outages_client
from utils.timezone_utils import (
    DEFAULT_DND_END_TIME,
    DEFAULT_DND_START_TIME,
    sqlite_utc_timestamp,
    tzinfo_from_name,
    utc_now,
)

logger = logging.getLogger(__name__)

ALL_KATOWICE_LABEL = "All Katowice"
DEFAULT_CITY = "Katowice"


class PowerOutagesCog(commands.Cog, name="Power Outages"):
    """Katowice power outage checks and per-user DM alerts (TAURON Dystrybucja)."""

    def __init__(self, bot: commands.Bot, db_manager):
        self.bot = bot
        self.db_manager = db_manager

    async def cog_load(self):
        """Patch DM contexts on the /power command group and start background polling."""
        def _patch(cmd: Any) -> None:
            app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)(cmd)
            app_commands.allowed_installs(guilds=True, users=True)(cmd)

        try:
            hybrid_group = getattr(self, "power", None)
            app_group = getattr(hybrid_group, "app_command", None)
            if app_group is not None:
                _patch(app_group)
                for child in app_group.walk_commands():
                    _patch(child)
        except Exception as exc:
            logger.debug("Could not patch DM contexts for /power: %s", exc)

        self.check_power_outages.start()
        logger.info("PowerOutagesCog loaded, DM contexts patched, and check_power_outages task started.")

    async def cog_unload(self):
        """Cancel the background outage polling loop when the cog unloads."""
        self.check_power_outages.cancel()
        logger.info("PowerOutagesCog unloaded and check_power_outages task cancelled.")

    async def _send_ctx(
        self,
        ctx: commands.Context,
        content: Optional[str] = None,
        *,
        embed: Optional[discord.Embed] = None,
        ephemeral: bool = True,
    ) -> None:
        kwargs: Dict[str, Any] = {}
        if content is not None:
            kwargs["content"] = content
        if embed is not None:
            kwargs["embed"] = embed
        if getattr(ctx, "interaction", None) and getattr(ctx, "guild", None) is not None:
            kwargs["ephemeral"] = bool(ephemeral)
        await ctx.send(**kwargs)

    async def _defer_ctx(self, ctx: commands.Context, *, ephemeral: bool = True) -> None:
        if not getattr(ctx, "interaction", None):
            return
        ephemeral_eff = bool(ephemeral) and getattr(ctx, "guild", None) is not None
        await ctx.defer(ephemeral=ephemeral_eff)

    async def _is_user_in_dnd(
        self,
        user_id: int,
        tz_name: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> bool:
        """Evaluate the user's Do Not Disturb window [start, end) in their local timezone."""
        if not self.db_manager:
            return False
        try:
            dnd_enabled = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_preference, user_id, "dnd_enabled", False
            )
            if not dnd_enabled:
                return False

            dnd_start_str = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_preference, user_id, "dnd_start_time", DEFAULT_DND_START_TIME
            )
            dnd_end_str = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_preference, user_id, "dnd_end_time", DEFAULT_DND_END_TIME
            )
            try:
                dnd_start = datetime.strptime(str(dnd_start_str), "%H:%M").time()
                dnd_end = datetime.strptime(str(dnd_end_str), "%H:%M").time()
            except ValueError:
                dnd_start = time(0, 0)
                dnd_end = time(0, 0)

            if dnd_start == dnd_end:
                return False

            ref_utc = now_utc or utc_now()
            tz = tzinfo_from_name(tz_name)
            now_t = ref_utc.astimezone(tz).time()

            if dnd_start < dnd_end:
                return dnd_start <= now_t < dnd_end
            return now_t >= dnd_start or now_t < dnd_end
        except Exception:
            return False

    @staticmethod
    def _format_outage_window(
        start_dt: Optional[datetime],
        end_dt: Optional[datetime],
        tz,
    ) -> str:
        if start_dt and end_dt:
            s_local = start_dt.astimezone(tz)
            e_local = end_dt.astimezone(tz)
            if s_local.date() == e_local.date():
                window = f"{s_local.strftime('%d.%m.%Y %H:%M')}–{e_local.strftime('%H:%M')}"
            else:
                window = f"{s_local.strftime('%d.%m.%Y %H:%M')} – {e_local.strftime('%d.%m.%Y %H:%M')}"
            return f"{window} (<t:{int(start_dt.timestamp())}:R>)"
        if start_dt:
            s_local = start_dt.astimezone(tz)
            return f"From {s_local.strftime('%d.%m.%Y %H:%M')} (<t:{int(start_dt.timestamp())}:R>)"
        if end_dt:
            e_local = end_dt.astimezone(tz)
            return f"Until {e_local.strftime('%d.%m.%Y %H:%M')}"
        return "Schedule not specified"

    @staticmethod
    def _subscription_label(sub: Dict[str, Any]) -> str:
        if sub.get("street_key") == tauron_outages_client.ALL_STREETS_KEY:
            return ALL_KATOWICE_LABEL
        street_q = str(sub.get("street_query") or "").strip()
        if not street_q:
            return ALL_KATOWICE_LABEL
        hn = str(sub.get("house_number") or "").strip()
        return f"{street_q} {hn}" if hn else street_q

    def _build_alert_embed(
        self,
        outage: Dict[str, Any],
        event_kind: str,
        matched_labels: List[str],
        tz,
    ) -> discord.Embed:
        is_unplanned = bool(outage.get("is_unplanned"))
        if event_kind == "updated":
            title = "🔄 Power Outage Updated — Katowice"
            color = discord.Color.gold()
        elif event_kind == "reminder":
            title = "⏰ Power Outage Starting Soon — Katowice"
            color = discord.Color.orange()
        elif is_unplanned:
            title = "⚡ Power Outage (Awaria) — Katowice"
            color = discord.Color.red()
        else:
            title = "🔌 Planned Power Outage — Katowice"
            color = discord.Color.orange()

        type_label = "Awaria (unplanned)" if is_unplanned else "Planowane wyłączenie (planned)"
        schedule_str = self._format_outage_window(outage.get("start_dt"), outage.get("end_dt"), tz)
        area_text = str(outage.get("katowice_message") or outage.get("message") or "No details provided.").strip()
        if len(area_text) > 1024:
            area_text = area_text[:1021] + "..."

        embed = discord.Embed(
            title=title,
            url=tauron_outages_client.TAURON_OUTAGES_PAGE_URL,
            color=color,
            timestamp=utc_now(),
        )
        embed.add_field(name="Type", value=type_label, inline=True)
        embed.add_field(name="Schedule", value=schedule_str, inline=True)
        embed.add_field(name="Affected area", value=area_text, inline=False)
        embed.add_field(name="Matched filter", value=", ".join(matched_labels)[:1024], inline=False)
        embed.set_footer(text="Source: TAURON Dystrybucja | Manage with /power list")
        return embed

    async def _deliver_dm(self, user_id: int, embed: discord.Embed) -> str:
        """Deliver DM embed. Returns 'ok', 'blocked' (permanent user failure), or 'error' (transient)."""
        user = self.bot.get_user(user_id)
        if not user:
            try:
                user = await self.bot.fetch_user(user_id)
            except discord.NotFound:
                return "blocked"
            except discord.HTTPException:
                return "error"
        if not user:
            return "blocked"

        try:
            await user.send(embed=embed)
            return "ok"
        except discord.Forbidden:
            logger.warning("Cannot DM user %s for power outage alert (Forbidden).", user_id)
            return "blocked"
        except discord.HTTPException as exc:
            logger.warning("Failed to DM user %s for power outage alert: %s", user_id, exc)
            return "error"

    @tasks.loop(minutes=10)
    async def check_power_outages(self):
        """Poll TAURON Dystrybucja for Katowice outages and send DM alerts to subscribers."""
        if not self.db_manager:
            return

        all_subs = await self.bot.loop.run_in_executor(
            None, self.db_manager.get_all_power_outage_subscriptions, DEFAULT_CITY
        )
        if not all_subs:
            return

        now_utc = utc_now()
        outages = await self.bot.loop.run_in_executor(
            None, tauron_outages_client.get_katowice_outages, now_utc
        )
        if outages is None:
            logger.warning("Skipping power outage check cycle because TAURON API fetch failed.")
            return

        subs_by_user: Dict[int, List[Dict[str, Any]]] = {}
        for sub in all_subs:
            try:
                uid = int(sub["user_id"])
            except (KeyError, TypeError, ValueError):
                continue
            subs_by_user.setdefault(uid, []).append(sub)

        for user_id, subs in subs_by_user.items():
            tz_name = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_preference, user_id, "timezone", "Europe/Warsaw"
            )
            tz = tzinfo_from_name(tz_name)
            in_dnd = await self._is_user_in_dnd(user_id, tz_name, now_utc)

            for outage in outages:
                matched_subs = [
                    sub
                    for sub in subs
                    if tauron_outages_client.matches_street(
                        outage.get("message", ""),
                        sub.get("street_key", ""),
                        sub.get("house_number", ""),
                    )
                ]
                if not matched_subs:
                    continue

                matched_labels: List[str] = []
                for sub in matched_subs:
                    label = self._subscription_label(sub)
                    if label not in matched_labels:
                        matched_labels.append(label)

                lead_minutes = max(int(sub.get("lead_minutes") or 0) for sub in matched_subs)
                outage_id = outage["outage_id"]
                state = await self.bot.loop.run_in_executor(
                    None, self.db_manager.get_power_outage_notification_state, user_id, outage_id
                )

                is_planned = bool(outage.get("is_planned"))
                start_dt: Optional[datetime] = outage.get("start_dt")
                end_dt: Optional[datetime] = outage.get("end_dt")
                start_iso = str(outage.get("start_iso") or "")
                content_hash = str(outage.get("content_hash") or "")

                event_kind: Optional[str] = None
                next_reminded_start_at: Optional[str] = state.get("reminded_start_at") if state else None

                if state is None:
                    if is_planned and in_dnd:
                        continue
                    event_kind = "new"
                    if is_planned and start_dt is not None:
                        if lead_minutes <= 0 or start_dt <= now_utc + timedelta(minutes=lead_minutes):
                            next_reminded_start_at = start_iso
                        else:
                            next_reminded_start_at = None
                    else:
                        next_reminded_start_at = None
                elif state.get("content_hash") != content_hash:
                    if is_planned and in_dnd:
                        continue
                    event_kind = "updated"
                    if (
                        is_planned
                        and start_dt is not None
                        and lead_minutes > 0
                        and start_dt > now_utc + timedelta(minutes=lead_minutes)
                    ):
                        next_reminded_start_at = None
                    elif is_planned and start_dt is not None:
                        next_reminded_start_at = start_iso
                    else:
                        next_reminded_start_at = None
                elif (
                    is_planned
                    and lead_minutes > 0
                    and start_dt is not None
                    and state.get("reminded_start_at") != start_iso
                    and now_utc < start_dt <= now_utc + timedelta(minutes=lead_minutes)
                ):
                    event_kind = "reminder"
                    next_reminded_start_at = start_iso
                else:
                    continue

                embed = self._build_alert_embed(outage, event_kind, matched_labels, tz)
                delivery = await self._deliver_dm(user_id, embed)
                if delivery == "blocked":
                    break
                if delivery != "ok":
                    continue

                last_end_at_str = sqlite_utc_timestamp(end_dt) if end_dt is not None else None
                await self.bot.loop.run_in_executor(
                    None,
                    self.db_manager.upsert_power_outage_notification_state,
                    user_id,
                    outage_id,
                    content_hash,
                    next_reminded_start_at,
                    last_end_at_str,
                )

        cutoff_str = sqlite_utc_timestamp(now_utc - timedelta(days=7))
        await self.bot.loop.run_in_executor(
            None, self.db_manager.prune_expired_power_outage_notifications, cutoff_str
        )

    @check_power_outages.before_loop
    async def before_check_power_outages(self):
        await self.bot.wait_until_ready()

    async def _katowice_street_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> List[app_commands.Choice[str]]:
        try:
            q = (current or "").strip()
            if len(q) < 3:
                return []
            streets = await self.bot.loop.run_in_executor(
                None, tauron_outages_client.search_katowice_streets, q
            )
            return [
                app_commands.Choice(name=s["full_name"][:100], value=s["name"][:100])
                for s in (streets or [])[:25]
                if s.get("name") and s.get("full_name")
            ]
        except Exception:
            return []

    async def _subscribed_street_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> List[app_commands.Choice[str]]:
        try:
            if not self.db_manager:
                return []
            subs = await self.bot.loop.run_in_executor(
                None,
                self.db_manager.get_user_power_outage_subscriptions,
                interaction.user.id,
                DEFAULT_CITY,
            )
            if not subs:
                return []

            current_norm = tauron_outages_client.normalize_polish_text(current or "")
            choices: List[app_commands.Choice[str]] = []
            for sub in subs:
                label = self._subscription_label(sub)
                val = (
                    tauron_outages_client.ALL_STREETS_KEY
                    if sub.get("street_key") == tauron_outages_client.ALL_STREETS_KEY
                    else label
                )
                if not current_norm or current_norm in tauron_outages_client.normalize_polish_text(label):
                    choices.append(app_commands.Choice(name=label[:100], value=val[:100]))

            if not current_norm or "all" in current_norm:
                choices.append(app_commands.Choice(name="All subscriptions (clear all)", value="all"))
            return choices[:25]
        except Exception:
            return []

    @commands.hybrid_group(
        name="power",
        invoke_without_command=True,
        description="Katowice power outage checks and DM alerts (TAURON Dystrybucja).",
    )
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.allowed_installs(guilds=True, users=True)
    async def power(self, ctx: commands.Context):
        """Show usage for Katowice power outage commands."""
        await self._send_ctx(
            ctx,
            "**Katowice Power Outage Commands (TAURON Dystrybucja):**\n"
            "`/power check [street] [house_number]` — check current and upcoming outages\n"
            "`/power subscribe [street] [house_number] [lead_minutes]` — subscribe to DM alerts (leave street empty for all Katowice)\n"
            "`/power unsubscribe [street]` — remove a subscription (or `all`)\n"
            "`/power list` — view your active alert subscriptions\n"
            "*Prefix tip: quote multi-word streets, e.g. `!power check \"Armii Krajowej 229a\"`.*",
            ephemeral=True,
        )

    @power.command(name="check", description="Check current and upcoming power outages in Katowice.")
    @app_commands.describe(
        street="Optional Katowice street name (leave empty for all Katowice).",
        house_number="Optional house number, e.g. 229a (can also be included in street).",
    )
    @app_commands.autocomplete(street=_katowice_street_autocomplete)
    async def power_check(
        self,
        ctx: commands.Context,
        street: Optional[str] = None,
        house_number: Optional[str] = None,
    ):
        """Fetch and display active/upcoming power outages in Katowice."""
        split_street, split_hn = tauron_outages_client.split_street_and_house_number(street, house_number)
        norm_hn = tauron_outages_client.normalize_house_number(split_hn)
        if norm_hn is None:
            await self._send_ctx(
                ctx,
                "❌ Invalid house number format. Use a number like `229` or `229a`.",
                ephemeral=True,
            )
            return

        street_key = tauron_outages_client.normalize_street_key(split_street)
        if not street_key:
            await self._send_ctx(
                ctx,
                "❌ Please provide a street name (not only a prefix like `ul.`).",
                ephemeral=True,
            )
            return
        if street_key == tauron_outages_client.ALL_STREETS_KEY and norm_hn:
            await self._send_ctx(
                ctx,
                "❌ Please specify a street name when filtering by house number.",
                ephemeral=True,
            )
            return

        await self._defer_ctx(ctx, ephemeral=False)

        now_utc = utc_now()
        outages = await self.bot.loop.run_in_executor(
            None, tauron_outages_client.get_katowice_outages, now_utc
        )
        if outages is None:
            await self._send_ctx(
                ctx,
                "❌ Could not fetch outage data from TAURON Dystrybucja right now. Please try again shortly.",
                ephemeral=False,
            )
            return

        if street_key == tauron_outages_client.ALL_STREETS_KEY:
            filtered = outages
            scope_label = ALL_KATOWICE_LABEL
        else:
            filtered = [
                outage
                for outage in outages
                if tauron_outages_client.matches_street(outage.get("message", ""), street_key, norm_hn)
            ]
            street_display = (split_street or "").strip()
            scope_label = f"{street_display} {norm_hn}".strip() if norm_hn else street_display
            if len(scope_label) > 120:
                scope_label = scope_label[:117] + "..."

        tz_name = "Europe/Warsaw"
        if self.db_manager:
            tz_name = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_preference, ctx.author.id, "timezone", "Europe/Warsaw"
            )
        tz = tzinfo_from_name(tz_name)

        if not filtered:
            embed = discord.Embed(
                title=f"⚡ Katowice Power Outages — {scope_label}"[:256],
                description="✅ No active or planned power outages reported right now.",
                url=tauron_outages_client.TAURON_OUTAGES_PAGE_URL,
                color=discord.Color.green(),
                timestamp=now_utc,
            )
            embed.set_footer(text="Source: TAURON Dystrybucja")
            await self._send_ctx(ctx, embed=embed, ephemeral=False)
            return

        lines: List[str] = []
        shown = 0
        for outage in filtered[:10]:
            badge = "⚡ **Awaria**" if outage.get("is_unplanned") else "🔌 **Planowane**"
            window = self._format_outage_window(outage.get("start_dt"), outage.get("end_dt"), tz)
            msg = str(outage.get("katowice_message") or outage.get("message") or "").strip()
            if len(msg) > 220:
                msg = msg[:217] + "..."
            entry = f"{badge} • {window}\n{msg}"
            candidate = "\n\n".join(lines + [entry])
            if len(candidate) > 3800:
                break
            lines.append(entry)
            shown += 1

        remaining = len(filtered) - shown
        description = "\n\n".join(lines)
        if remaining > 0:
            description += f"\n\n*...and {remaining} more outage(s). Filter by street or check the TAURON map.*"

        embed = discord.Embed(
            title=f"⚡ Katowice Power Outages — {scope_label} ({len(filtered)})"[:256],
            description=description[:4096],
            url=tauron_outages_client.TAURON_OUTAGES_PAGE_URL,
            color=discord.Color.orange(),
            timestamp=now_utc,
        )
        embed.set_footer(text="Source: TAURON Dystrybucja | Subscribe with /power subscribe")
        await self._send_ctx(ctx, embed=embed, ephemeral=False)

    @power.command(name="subscribe", description="Subscribe to DM alerts for Katowice power outages.")
    @app_commands.describe(
        street="Katowice street name (leave empty for all Katowice).",
        house_number="Optional house number, e.g. 229a (can also be included in street).",
        lead_minutes="Minutes before a planned outage to send a reminder (default: 60, 0 to disable).",
    )
    @app_commands.autocomplete(street=_katowice_street_autocomplete)
    async def power_subscribe(
        self,
        ctx: commands.Context,
        street: Optional[str] = None,
        house_number: Optional[str] = None,
        lead_minutes: int = 60,
    ):
        """Subscribe the user to DM alerts for Katowice power outages."""
        if not self.db_manager:
            await self._send_ctx(ctx, "❌ Database is not available right now.", ephemeral=True)
            return

        if lead_minutes < 0 or lead_minutes > 1440:
            await self._send_ctx(
                ctx,
                "❌ `lead_minutes` must be between `0` and `1440` minutes (24 hours).",
                ephemeral=True,
            )
            return

        split_street, split_hn = tauron_outages_client.split_street_and_house_number(street, house_number)
        norm_hn = tauron_outages_client.normalize_house_number(split_hn)
        if norm_hn is None:
            await self._send_ctx(
                ctx,
                "❌ Invalid house number format. Use a number like `229` or `229a`.",
                ephemeral=True,
            )
            return

        street_key = tauron_outages_client.normalize_street_key(split_street)
        if street_key == tauron_outages_client.ALL_STREETS_KEY and norm_hn:
            await self._send_ctx(
                ctx,
                "❌ Please specify a street name when filtering by house number.",
                ephemeral=True,
            )
            return

        if street_key != tauron_outages_client.ALL_STREETS_KEY and len(street_key) < 2:
            await self._send_ctx(
                ctx,
                "❌ Please provide at least 2 characters for the street name, or leave it empty for all of Katowice.",
                ephemeral=True,
            )
            return

        street_query = (
            ALL_KATOWICE_LABEL
            if street_key == tauron_outages_client.ALL_STREETS_KEY
            else (split_street or "").strip()
        )
        scope_display = f"{street_query} {norm_hn}".strip() if norm_hn else street_query

        await self._defer_ctx(ctx, ephemeral=True)

        saved = await self.bot.loop.run_in_executor(
            None,
            self.db_manager.add_power_outage_subscription,
            ctx.author.id,
            street_query,
            street_key,
            lead_minutes,
            DEFAULT_CITY,
            norm_hn,
        )
        if not saved:
            await self._send_ctx(ctx, "❌ Failed to save your subscription. Please try again.", ephemeral=True)
            return

        now_utc = utc_now()
        outages = await self.bot.loop.run_in_executor(
            None, tauron_outages_client.get_katowice_outages, now_utc
        )

        tz_name = await self.bot.loop.run_in_executor(
            None, self.db_manager.get_user_preference, ctx.author.id, "timezone", "Europe/Warsaw"
        )
        tz = tzinfo_from_name(tz_name)

        reminder_desc = f"{lead_minutes} min before start" if lead_minutes > 0 else "Disabled"
        embed = discord.Embed(
            title="✅ Power Outage Alerts Enabled — Katowice",
            description=(
                f"**Scope:** {scope_display}\n"
                f"**Pre-start reminder:** {reminder_desc}\n"
                f"**Delivery:** Direct Message (DM)"
            )[:4096],
            color=discord.Color.green(),
            timestamp=now_utc,
        )

        if outages is not None:
            matching = [
                outage
                for outage in outages
                if tauron_outages_client.matches_street(outage.get("message", ""), street_key, norm_hn)
            ]
            for outage in matching:
                outage_id = outage["outage_id"]
                existing = await self.bot.loop.run_in_executor(
                    None, self.db_manager.get_power_outage_notification_state, ctx.author.id, outage_id
                )
                is_planned = bool(outage.get("is_planned"))
                start_dt: Optional[datetime] = outage.get("start_dt")
                end_dt: Optional[datetime] = outage.get("end_dt")
                start_iso = str(outage.get("start_iso") or "")
                content_hash = str(outage.get("content_hash") or "")

                if existing is None or existing.get("content_hash") != content_hash:
                    if (
                        is_planned
                        and start_dt is not None
                        and lead_minutes > 0
                        and start_dt > now_utc + timedelta(minutes=lead_minutes)
                    ):
                        reminded_start_at = None
                    elif is_planned and start_dt is not None:
                        reminded_start_at = start_iso
                    else:
                        reminded_start_at = None
                    last_end_at_str = sqlite_utc_timestamp(end_dt) if end_dt is not None else None
                    await self.bot.loop.run_in_executor(
                        None,
                        self.db_manager.upsert_power_outage_notification_state,
                        ctx.author.id,
                        outage_id,
                        content_hash,
                        reminded_start_at,
                        last_end_at_str,
                    )

            if matching:
                preview_lines = []
                for outage in matching[:5]:
                    badge = "⚡ Awaria" if outage.get("is_unplanned") else "🔌 Planowane"
                    window = self._format_outage_window(outage.get("start_dt"), outage.get("end_dt"), tz)
                    msg = str(outage.get("katowice_message") or outage.get("message") or "").strip()
                    if len(msg) > 140:
                        msg = msg[:137] + "..."
                    preview_lines.append(f"• {badge} ({window})\n  {msg}")
                preview_val = "\n".join(preview_lines)
                if len(matching) > 5:
                    preview_val += f"\n*...and {len(matching) - 5} more.*"
                embed.add_field(
                    name=f"Currently Matching Outages ({len(matching)})",
                    value=preview_val[:1024],
                    inline=False,
                )
            else:
                embed.add_field(
                    name="Currently Matching Outages",
                    value="None active or planned right now.",
                    inline=False,
                )

        embed.set_footer(text="Checks run every 10 minutes via TAURON Dystrybucja")
        await self._send_ctx(ctx, embed=embed, ephemeral=True)

    @power.command(name="unsubscribe", description="Unsubscribe from Katowice power outage DM alerts.")
    @app_commands.describe(street="Subscribed street name to remove, or 'all' to remove all.")
    @app_commands.autocomplete(street=_subscribed_street_autocomplete)
    async def power_unsubscribe(self, ctx: commands.Context, *, street: Optional[str] = None):
        """Remove one or all Katowice power outage subscriptions for the user."""
        if not self.db_manager:
            await self._send_ctx(ctx, "❌ Database is not available right now.", ephemeral=True)
            return

        raw = (street or "").strip()
        norm_raw = tauron_outages_client.normalize_polish_text(raw)

        if norm_raw in {"all", "wszystkie"}:
            removed = await self.bot.loop.run_in_executor(
                None, self.db_manager.clear_power_outage_subscriptions, ctx.author.id, DEFAULT_CITY
            )
            if removed > 0:
                await self._send_ctx(
                    ctx,
                    f"✅ Removed all **{removed}** Katowice power outage subscription(s).",
                    ephemeral=True,
                )
            else:
                await self._send_ctx(ctx, "ℹ️ You don't have any active power outage subscriptions.", ephemeral=True)
            return

        if not raw:
            subs = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_power_outage_subscriptions, ctx.author.id, DEFAULT_CITY
            )
            if len(subs) == 1 and subs[0].get("street_key") == tauron_outages_client.ALL_STREETS_KEY:
                street_key = tauron_outages_client.ALL_STREETS_KEY
                norm_hn = ""
                label = ALL_KATOWICE_LABEL
            else:
                await self._send_ctx(
                    ctx,
                    "ℹ️ Please specify a street to unsubscribe from, or pass `all` to clear all subscriptions.",
                    ephemeral=True,
                )
                return
        elif tauron_outages_client.normalize_street_key(raw) == tauron_outages_client.ALL_STREETS_KEY:
            street_key = tauron_outages_client.ALL_STREETS_KEY
            norm_hn = ""
            label = ALL_KATOWICE_LABEL
        else:
            split_street, split_hn = tauron_outages_client.split_street_and_house_number(raw, None)
            norm_hn = tauron_outages_client.normalize_house_number(split_hn) or ""
            street_key = tauron_outages_client.normalize_street_key(split_street)
            street_display = (split_street or "").strip()
            label = f"{street_display} {norm_hn}".strip() if norm_hn else raw

        removed = False
        if street_key != tauron_outages_client.ALL_STREETS_KEY and not norm_hn:
            user_subs = await self.bot.loop.run_in_executor(
                None, self.db_manager.get_user_power_outage_subscriptions, ctx.author.id, DEFAULT_CITY
            )
            same_street = [s for s in user_subs if s.get("street_key") == street_key]
            exact_plain = [s for s in same_street if not str(s.get("house_number") or "")]
            if not exact_plain and len(same_street) > 1:
                options = ", ".join(f"`{self._subscription_label(s)}`" for s in same_street)
                await self._send_ctx(
                    ctx,
                    f"ℹ️ You have several subscriptions on this street: {options}. "
                    "Please include the house number to choose one.",
                    ephemeral=True,
                )
                return
            if not exact_plain and len(same_street) == 1:
                label = self._subscription_label(same_street[0])
                norm_hn = str(same_street[0].get("house_number") or "")

        removed = await self.bot.loop.run_in_executor(
            None,
            self.db_manager.remove_power_outage_subscription,
            ctx.author.id,
            street_key,
            DEFAULT_CITY,
            norm_hn,
        )
        if removed:
            await self._send_ctx(ctx, f"✅ Unsubscribed from **{label}** power outage alerts.", ephemeral=True)
        else:
            await self._send_ctx(ctx, f"ℹ️ No subscription found matching **{label}**.", ephemeral=True)

    @power.command(name="list", description="List your Katowice power outage alert subscriptions.")
    async def power_list(self, ctx: commands.Context):
        """Display all active Katowice power outage alert subscriptions for the user."""
        if not self.db_manager:
            await self._send_ctx(ctx, "❌ Database is not available right now.", ephemeral=True)
            return

        subs = await self.bot.loop.run_in_executor(
            None, self.db_manager.get_user_power_outage_subscriptions, ctx.author.id, DEFAULT_CITY
        )
        if not subs:
            await self._send_ctx(
                ctx,
                "ℹ️ You have no active Katowice power outage subscriptions. Use `/power subscribe` to add one.",
                ephemeral=True,
            )
            return

        lines = []
        for sub in subs:
            label = self._subscription_label(sub)
            lead = int(sub.get("lead_minutes") or 0)
            lead_txt = f"{lead} min reminder" if lead > 0 else "no pre-start reminder"
            lines.append(f"• **{label}** ({lead_txt})")

        embed = discord.Embed(
            title="⚡ Your Katowice Power Outage Subscriptions",
            description="\n".join(lines)[:4096],
            color=discord.Color.blue(),
            timestamp=utc_now(),
        )
        embed.set_footer(text="Planned announcements respect /settings dnd; awarie & pre-start reminders are sent immediately.")
        await self._send_ctx(ctx, embed=embed, ephemeral=True)

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError):
        """Provide clear feedback on invalid prefix arguments (e.g. unquoted multi-word streets)."""
        if isinstance(error, commands.UserInputError):
            await self._send_ctx(
                ctx,
                "❌ Invalid arguments. For multi-word street names with prefix commands, wrap the street in quotes, e.g. `!power subscribe \"ul. Armii Krajowej 229a\"` (or use `/power`).",
                ephemeral=True,
            )
            return


async def setup(bot: commands.Bot):
    await bot.add_cog(PowerOutagesCog(bot, getattr(bot, "db_manager", None)))
    logger.info("PowerOutagesCog has been loaded.")
