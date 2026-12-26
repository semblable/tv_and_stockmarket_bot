# cogs/tv_shows.py

import discord
from discord.ext import commands, tasks
from api_clients import tmdb_client, tvmaze_client
from api_clients.tmdb_client import TMDBError, TMDBConnectionError, TMDBAPIError
from datetime import datetime, date, timedelta, timezone
import calendar
import asyncio
import io
import logging
import json
import typing
from utils.paginator import BasePaginatorView, SelectionView, NUMBER_EMOJIS
from utils.timezone_utils import tzinfo_from_name

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

logger = logging.getLogger(__name__)

ITEMS_PER_PAGE_DEFAULT = 5
SCHEDULE_FETCH_CONCURRENCY = 6
TMDB_FETCH_CONCURRENCY = 10

class MyTVShowsPaginatorView(BasePaginatorView):
    def __init__(self, *, timeout=300, user_id: int, all_subs: list, bot_instance, items_per_page: int = ITEMS_PER_PAGE_DEFAULT):
        super().__init__(timeout=timeout, user_id=user_id, items=all_subs, items_per_page=items_per_page)
        self.bot = bot_instance # Needed for async tasks (run_in_executor)

    async def _get_embed_for_current_page(self) -> discord.Embed:
        self._update_button_states()
        
        embed = discord.Embed(title="My TV Shows", color=discord.Color.blue())

        if not self.items:
            embed.description = "You have no TV show subscriptions."
            return embed

        start_index = self.current_page * self.items_per_page
        end_index = start_index + self.items_per_page
        page_subs = self.items[start_index:end_index]

        if not page_subs and self.total_pages > 0 :
            embed.description = "No subscriptions to display on this page."
            return embed
            
        footer_parts = []
        if self.items:
            footer_parts.append(f"Showing {len(page_subs)} of {len(self.items)} total.")
        footer_parts.append("Data from TMDB.")
        embed.set_footer(text=" ".join(footer_parts))

        # Fetch show details concurrently via asyncio.gather
        show_ids = [sub['show_tmdb_id'] for sub in page_subs]
        fetch_tasks = [
            self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, sid)
            for sid in show_ids
        ]
        show_details_list = await asyncio.gather(*fetch_tasks, return_exceptions=True)

        shows_with_errors = 0
        for sub, details_or_exc in zip(page_subs, show_details_list):
            show_id = sub['show_tmdb_id']
            show_name = sub['show_name']
            
            next_episode_str = "🗓️ Next: Loading..."
            last_notified_str = "🔔 Notified: Never"

            if isinstance(details_or_exc, TMDBConnectionError):
                next_episode_str = "🗓️ Next: ⚠️ Connection Error"
                shows_with_errors += 1
            elif isinstance(details_or_exc, TMDBAPIError):
                next_episode_str = "🗓️ Next: ⚠️ API Error"
                shows_with_errors += 1
            elif isinstance(details_or_exc, Exception):
                logger.error(f"PaginatorView: TMDB API error for show {show_id} ('{show_name}'): {details_or_exc}")
                next_episode_str = "🗓️ Next: ⚠️ Error loading data"
                shows_with_errors += 1
            else:
                show_details_tmdb = details_or_exc
                if show_details_tmdb and show_details_tmdb.get('next_episode_to_air'):
                    next_ep = show_details_tmdb['next_episode_to_air']
                    ep_name = next_ep.get('name', 'TBA')
                    ep_season = next_ep.get('season_number', 'S?')
                    ep_num = next_ep.get('episode_number', 'E?')
                    ep_air_date_str = next_ep.get('air_date', 'Unknown date')
                    if ep_air_date_str and ep_air_date_str != 'Unknown date':
                        try:
                            date_obj = datetime.strptime(ep_air_date_str, '%Y-%m-%d').date()
                            ep_air_date_str = date_obj.strftime('%b %d, %Y')
                        except ValueError:
                            pass
                    next_episode_str = f"🗓️ Next: S{ep_season:02d}E{ep_num:02d} - {ep_name} ({ep_air_date_str})"
                else:
                    next_episode_str = "🗓️ Next: No upcoming episode data"

            last_notified_info = sub.get('last_notified_episode_details')
            if isinstance(last_notified_info, str):
                try:
                    last_notified_info = json.loads(last_notified_info)
                except json.JSONDecodeError:
                    logger.warning(f"PaginatorView: Could not parse last_notified_episode_details JSON for show {show_id}: {last_notified_info}")
                    last_notified_info = None
            
            if isinstance(last_notified_info, dict):
                ln_name = last_notified_info.get('name', 'TBA')
                ln_season = last_notified_info.get('season_number', 'S?')
                ln_episode = last_notified_info.get('episode_number', 'E?')
                last_notified_str = f"🔔 Notified: S{ln_season:02d}E{ln_episode:02d} - {ln_name}"
            
            field_value = f"{next_episode_str}\n{last_notified_str}"
            tmdb_link = f"https://www.themoviedb.org/tv/{show_id}"
            field_value_with_link = f"{field_value}\n[View on TMDB]({tmdb_link})"
            embed.add_field(name=f"📺 {show_name}", value=field_value_with_link, inline=False)
        
        current_description = embed.description if embed.description else ""
        if shows_with_errors > 0:
            error_msg = f"⚠️ Encountered errors loading data for {shows_with_errors} show(s) on this page."
            current_description = f"{current_description}\n{error_msg}".strip()
        
        if not embed.fields and page_subs:
            current_description = (current_description or "") + "\nCould not display subscription details for this page."
        
        if current_description:
            embed.description = current_description
            
        return embed


class TVShows(commands.Cog):
    def __init__(self, bot, db_manager):
        self.bot = bot
        self.db_manager = db_manager
        logger.info("TVShows Cog: Initializing and starting tasks.")
        self.check_new_episodes.start()
        self.check_monthly_tv_digest.start()

    @staticmethod
    def _parse_tvmaze_airstamp_to_utc(airstamp: typing.Optional[str]) -> typing.Optional[datetime]:
        """
        TVMaze episodes include `airstamp` (ISO-8601 with offset). We use this to avoid
        notifying at a fixed time (date-only) and instead notify when the episode actually releases.
        """
        if not airstamp or not isinstance(airstamp, str):
            return None
        try:
            # TVMaze typically returns "+00:00", but guard for "Z" too.
            normalized = airstamp.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalized)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    @staticmethod
    def _streaming_release_dt_utc(air_date_str: typing.Optional[str]) -> typing.Optional[datetime]:
        """
        TVMaze sets `airtime: ""` and synthesizes a noon-UTC `airstamp` (12:00:00+00:00)
        for streaming/webChannel episodes without a broadcast time.
        Map their `airdate` to 00:00 America/Los_Angeles (08:00 UTC / 09:00 CET in winter,
        07:00 UTC / 09:00 CEST in summer), falling back to fixed UTC-8 if zoneinfo data
        is unavailable.
        """
        if not air_date_str or not isinstance(air_date_str, str):
            return None
        try:
            air_day = date.fromisoformat(air_date_str.strip())
        except ValueError:
            return None
        pacific_tz = timezone(timedelta(hours=-8), name="PST")
        if ZoneInfo is not None:
            try:
                pacific_tz = ZoneInfo("America/Los_Angeles")
            except Exception:
                pass
        return datetime(air_day.year, air_day.month, air_day.day, 0, 0, tzinfo=pacific_tz).astimezone(timezone.utc)

    @classmethod
    def _get_episode_release_dt_utc(cls, ep: dict) -> typing.Optional[datetime]:
        if not ep or not isinstance(ep, dict):
            return None
        if "airtime" in ep and not str(ep.get("airtime") or "").strip() and cls._parse_tvmaze_airstamp_to_utc(ep.get("airstamp")) is not None:
            streaming_dt = cls._streaming_release_dt_utc(ep.get("airdate"))
            if streaming_dt:
                return streaming_dt
        dt = cls._parse_tvmaze_airstamp_to_utc(ep.get("airstamp"))
        if dt:
            return dt
        # Fallback: TVMaze can have airdate without airstamp for TBA episodes. Date-only is not precise;
        # we treat it as "unknown time" and avoid using it for exact release gating.
        return None

    @staticmethod
    def _episode_numbers(ep: dict) -> tuple[int, int]:
        season = ep.get("season_number")
        number = ep.get("episode_number")
        return season if isinstance(season, int) else -1, number if isinstance(number, int) else -1

    @classmethod
    def _format_episode_label(cls, ep: dict) -> str:
        season, number = cls._episode_numbers(ep)
        if number <= 0:
            return "Unnumbered episode"
        if season < 0:
            return f"Episode {number}"
        return f"S{season:02d}E{number:02d}"

    @staticmethod
    def _format_air_datetime_for_embed(ep: dict) -> str:
        """
        Prefer a precise UTC datetime if present; otherwise fall back to date string.
        """
        if isinstance(ep, dict):
            dt_str = ep.get("air_datetime_utc")
            if isinstance(dt_str, str):
                try:
                    dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    dt_utc = dt.astimezone(timezone.utc)
                    return dt_utc.strftime("%Y-%m-%d %H:%M UTC")
                except Exception:
                    pass
            air_date = ep.get("air_date")
            if isinstance(air_date, str) and air_date:
                return air_date
        return "Unknown"

    async def send_response(self, ctx, content=None, embed=None, embeds=None, ephemeral=True, wait=False, view=None):
        """Helper method to send responses that work with both slash commands and prefix commands"""
        if ctx.interaction:
            view_arg = view if view is not None else discord.utils.MISSING
            if embeds:
                return await ctx.interaction.followup.send(content=content, embeds=embeds, ephemeral=ephemeral, wait=wait, view=view_arg)
            elif content and embed:
                return await ctx.interaction.followup.send(content=content, embed=embed, ephemeral=ephemeral, wait=wait, view=view_arg)
            elif embed:
                return await ctx.interaction.followup.send(embed=embed, ephemeral=ephemeral, wait=wait, view=view_arg)
            else:
                return await ctx.interaction.followup.send(content, ephemeral=ephemeral, wait=wait, view=view_arg)
        else:
            # `ctx.send(..., view=None)` raises TypeError; only pass `view` when it's a real View.
            kwargs = {}
            if content is not None:
                kwargs["content"] = content
            if embed is not None:
                kwargs["embed"] = embed
            if embeds is not None:
                kwargs["embeds"] = embeds
            if view is not None:
                kwargs["view"] = view
            return await ctx.send(**kwargs)

    def cog_unload(self):
        logger.info("TVShows Cog: Unloading and cancelling background tasks.")
        self.check_new_episodes.cancel()
        self.check_monthly_tv_digest.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        logger.info("TVShows Cog is ready and listener has been triggered.")

    async def tv_autocomplete(self, interaction: discord.Interaction, current: str) -> typing.List[discord.app_commands.Choice[str]]:
        """
        Autocomplete for TV shows using TMDB search.
        """
        if not current:
             return []
        if len(current) < 3:
             return []
        
        results = await self.bot.loop.run_in_executor(None, tmdb_client.search_tv_shows, current)
        
        choices = []
        if results:
            for show in results[:25]:
                name = show.get('name') or show.get('original_name')
                if not name: continue
                year_str = show.get('first_air_date', '')
                year = year_str[:4] if year_str else ''
                label = f"{name} ({year})" if year else name
                choices.append(discord.app_commands.Choice(name=label[:100], value=name[:100]))
        return choices

    async def tv_subscription_autocomplete(self, interaction: discord.Interaction, current: str) -> typing.List[discord.app_commands.Choice[str]]:
        """
        Autocomplete for TV shows the user is subscribed to.
        """
        user_id = interaction.user.id
        try:
            subs = await self.bot.loop.run_in_executor(None, self.db_manager.get_user_tv_subscriptions, user_id)
        except Exception:
            return []
        
        if not subs:
            return []

        choices = []
        current_lower = current.lower()
        
        for sub in subs:
             name = sub.get('show_name')
             if not name: continue
             if current_lower in name.lower():
                 choices.append(discord.app_commands.Choice(name=name[:100], value=name[:100]))
        
        return choices[:25]

    async def _resolve_tvmaze_id(self, show_id: int, show_name: str) -> typing.Optional[int]:
        """Helper to resolve TVMaze ID from TMDB ID."""
        tvmaze_id = None
        try:
            # Fetch external IDs from TMDB
            details = await self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, show_id, "external_ids")
            if details and 'external_ids' in details:
                ext_ids = details['external_ids']
                imdb_id = ext_ids.get('imdb_id')
                thetvdb_id = ext_ids.get('tvdb_id')
                
                tvmaze_show = None
                if imdb_id:
                    tvmaze_show = await self.bot.loop.run_in_executor(None, tvmaze_client.lookup_show_by_imdb, imdb_id)
                
                if not tvmaze_show and thetvdb_id:
                    tvmaze_show = await self.bot.loop.run_in_executor(None, tvmaze_client.lookup_show_by_thetvdb, thetvdb_id)
                
                if tvmaze_show:
                    tvmaze_id = tvmaze_show.get('id')
                    logger.info(f"Resolved TVMaze ID {tvmaze_id} for show '{show_name}' (TMDB ID: {show_id})")
                else:
                    logger.warning(f"Could not resolve TVMaze ID for show '{show_name}' (TMDB ID: {show_id})")
        except Exception as e:
             logger.error(f"Error resolving TVMaze ID during subscription for {show_name}: {e}")
        return tvmaze_id

    @commands.hybrid_command(name="tv_subscribe", description="Subscribe to TV show notifications.")
    @discord.app_commands.describe(show_name="The name of the TV show to subscribe to")
    @discord.app_commands.autocomplete(show_name=tv_autocomplete)
    async def tv_subscribe(self, ctx: commands.Context, *, show_name: str):
        """
        Allows a user to subscribe to notifications for a specific TV show.
        """
        await ctx.defer(ephemeral=True)
        
        try:
            search_results = await self.bot.loop.run_in_executor(None, tmdb_client.search_tv_shows, show_name)
        except TMDBConnectionError:
            await self.send_response(ctx, "Could not connect to TMDB service. Please try again later.", ephemeral=True)
            return
        except TMDBAPIError:
            await self.send_response(ctx, "TMDB service is currently unavailable. Please try again later.", ephemeral=True)
            return
        except Exception as e:
            logger.error(f"Error searching for TV show '{show_name}': {e}")
            await self.send_response(ctx, f"Sorry, there was an unexpected error searching for '{show_name}'. Please try again later.", ephemeral=True)
            return

        if not search_results:
            await self.send_response(ctx, f"No shows found for '{show_name}'.", ephemeral=True)
            return

        selected_show = None

        if len(search_results) == 1:
            selected_show = search_results[0]
        elif len(search_results) > 1:
            exact_matches = [s for s in search_results if s.get('name', '').lower() == show_name.lower()]
            if len(exact_matches) == 1:
                 selected_show = exact_matches[0]
            else:
                display_results = search_results[:5]

                embeds_list = []
                message_content = "Multiple shows found. Please click the button for the show you want to subscribe to:"

                for i, show_data_item in enumerate(display_results):
                    year_str = show_data_item.get('first_air_date')
                    year = year_str[:4] if year_str and len(year_str) >= 4 else 'N/A'
                    
                    show_embed = discord.Embed(
                        description=f"{NUMBER_EMOJIS[i]} **{show_data_item['name']} ({year})**",
                        color=discord.Color.blue()
                    )
                    
                    poster_path = show_data_item.get('poster_path')
                    if poster_path:
                        poster_url = tmdb_client.get_poster_url(poster_path, size="w154")
                        if poster_url:
                            show_embed.set_thumbnail(url=poster_url)
                    
                    embeds_list.append(show_embed)

                view = SelectionView(ctx, display_results)
                await self.send_response(ctx, content=message_content, embeds=embeds_list, ephemeral=True, wait=True, view=view)
                
                await view.wait()
                
                if view.selected_result:
                    selected_show = view.selected_result
                else:
                    await self.send_response(ctx, "Selection timed out or cancelled.", ephemeral=True)
                    return

            if selected_show is None:
                await self.send_response(ctx, "Failed to make a selection. Subscription cancelled.", ephemeral=True)
                return

        show_id = selected_show['id']
        actual_show_name = selected_show['name']
        poster_path = selected_show.get('poster_path', "")

        # Resolve TVMaze ID
        tvmaze_id = await self._resolve_tvmaze_id(show_id, actual_show_name)

        try:
            success = await self.bot.loop.run_in_executor(None, self.db_manager.add_tv_show_subscription, ctx.author.id, show_id, actual_show_name, poster_path, tvmaze_id)
            if success:
                await self.send_response(ctx, f"Successfully subscribed to {actual_show_name}!", ephemeral=True)
            else:
                await self.send_response(ctx, f"Could not subscribe to {actual_show_name} due to a database error. Please try again later.", ephemeral=True)
        except Exception:
            logger.exception(f"Error adding TV subscription for user {ctx.author.id} to show {show_id} ('{actual_show_name}')")
            await self.send_response(ctx, f"Sorry, there was an error subscribing to '{actual_show_name}'. Please try again later.", ephemeral=True)

    @commands.hybrid_command(name="tv_batch_subscribe", description="Subscribe to multiple TV shows (comma-separated).")
    @discord.app_commands.describe(show_names="Comma-separated list of TV shows")
    async def tv_batch_subscribe(self, ctx: commands.Context, *, show_names: str):
        """
        Subscribe to multiple TV shows at once.
        Example: /tv_batch_subscribe show_names: Show A, Show B, Show C
        """
        await ctx.defer(ephemeral=True)
        
        shows = [s.strip() for s in show_names.split(',') if s.strip()]
        
        if not shows:
            await self.send_response(ctx, "Please provide a list of show names separated by commas.", ephemeral=True)
            return

        if len(shows) > 20:
             await self.send_response(ctx, "Please limit batch subscriptions to 20 shows at a time to avoid rate limits.", ephemeral=True)
             return

        results = {
            "success": [],
            "failed": [],
            "ambiguous": [],
            "already_subscribed": []
        }
        
        # Fetch existing subscriptions to check for duplicates
        try:
            existing_subs = await self.bot.loop.run_in_executor(None, self.db_manager.get_user_tv_subscriptions, ctx.author.id)
            existing_tmdb_ids = {sub['show_tmdb_id'] for sub in existing_subs}
        except Exception as e:
            logger.error(f"Error fetching existing subscriptions for batch subscribe: {e}")
            existing_tmdb_ids = set()

        for show_name in shows:
            try:
                search_results = await self.bot.loop.run_in_executor(None, tmdb_client.search_tv_shows, show_name)
            except Exception as e:
                logger.error(f"Batch subscribe search error for '{show_name}': {e}")
                results["failed"].append(f"{show_name} (Search Error)")
                continue

            if not search_results:
                results["failed"].append(f"{show_name} (Not Found)")
                continue

            selected_show = None
            
            # Auto-selection logic
            if len(search_results) == 1:
                selected_show = search_results[0]
            else:
                # Try to find exact match
                exact_matches = [s for s in search_results if s.get('name', '').lower() == show_name.lower()]
                if len(exact_matches) == 1:
                    selected_show = exact_matches[0]
                elif len(exact_matches) > 1:
                     # Multiple exact matches? Pick the most popular/first one?
                     # Usually the first one returned by TMDB is the most relevant.
                     selected_show = exact_matches[0] 
                else:
                     # No exact match. Check if the first result is a "very good" match?
                     # For batch, we might be strict to avoid wrong subscriptions.
                     # But users might expect loose matching.
                     # Let's go with: if strict match fails, mark as ambiguous.
                     results["ambiguous"].append(show_name)
                     continue
            
            if not selected_show:
                 results["failed"].append(show_name) # Should not happen given logic above
                 continue

            show_id = selected_show['id']
            actual_show_name = selected_show['name']
            
            if show_id in existing_tmdb_ids:
                results["already_subscribed"].append(actual_show_name)
                continue

            poster_path = selected_show.get('poster_path', "")
            
            tvmaze_id = await self._resolve_tvmaze_id(show_id, actual_show_name)

            try:
                success = await self.bot.loop.run_in_executor(
                    None, 
                    self.db_manager.add_tv_show_subscription, 
                    ctx.author.id, 
                    show_id, 
                    actual_show_name, 
                    poster_path, 
                    tvmaze_id
                )
                if success:
                    results["success"].append(actual_show_name)
                    existing_tmdb_ids.add(show_id) # Add to avoid dupes within the same batch if user listed twice
                else:
                    results["failed"].append(f"{actual_show_name} (Database Error)")
            except Exception:
                logger.exception(f"Error batch subscribing to {actual_show_name}")
                results["failed"].append(f"{actual_show_name} (Unknown Error)")
            
            # Small delay to be nice to APIs
            await asyncio.sleep(0.2)

        # Build Report
        embed = discord.Embed(title="Batch Subscription Results", color=discord.Color.blue())
        
        if results["success"]:
            success_str = "\n".join([f"✅ {name}" for name in results["success"]])
            embed.add_field(name="Subscribed", value=success_str[:1024], inline=False)
        
        if results["already_subscribed"]:
            already_str = "\n".join([f"ℹ️ {name}" for name in results["already_subscribed"]])
            embed.add_field(name="Already Subscribed", value=already_str[:1024], inline=False)

        if results["ambiguous"]:
            ambiguous_str = "\n".join([f"❓ {name}" for name in results["ambiguous"]])
            embed.add_field(name="Ambiguous (Please subscribe individually)", value=ambiguous_str[:1024], inline=False)
            
        if results["failed"]:
            failed_str = "\n".join([f"❌ {name}" for name in results["failed"]])
            embed.add_field(name="Failed", value=failed_str[:1024], inline=False)

        await self.send_response(ctx, embed=embed, ephemeral=True)

    @commands.hybrid_command(name="tv_unsubscribe", description="Unsubscribe from TV show notifications.")
    @discord.app_commands.describe(show_name="The name of the TV show to unsubscribe from")
    @discord.app_commands.autocomplete(show_name=tv_subscription_autocomplete)
    async def tv_unsubscribe(self, ctx: commands.Context, *, show_name: str):
        """
        Allows a user to unsubscribe from notifications for a specific TV show.
        """
        await ctx.defer(ephemeral=True)
        user_id = ctx.author.id

        try:
            subscriptions = await self.bot.loop.run_in_executor(None, self.db_manager.get_user_tv_subscriptions, user_id)
        except Exception as e:
            logger.error(f"Error getting subscriptions for user {user_id}: {e}")
            await self.send_response(ctx, "Sorry, there was an error fetching your subscriptions. Please try again later.", ephemeral=True)
            return

        if not subscriptions:
            await self.send_response(ctx, "You are not subscribed to any TV shows.", ephemeral=True)
            return

        matching_subscriptions = [
            sub for sub in subscriptions if show_name.lower() in sub['show_name'].lower()
        ]

        if not matching_subscriptions:
            await self.send_response(ctx, f"No show matching '{show_name}' found in your subscriptions. Use `/my_tv_shows` to see them.", ephemeral=True)
            return

        selected_show_to_unsubscribe = None

        if len(matching_subscriptions) == 1:
            selected_show_to_unsubscribe = matching_subscriptions[0]
        else:
            display_results = matching_subscriptions[:5]

            embeds_list = []
            message_content = "Multiple subscribed shows match. Please select the show to unsubscribe from:"

            for i, sub_data_item in enumerate(display_results):
                show_embed = discord.Embed(
                    description=f"{NUMBER_EMOJIS[i]} **{sub_data_item['show_name']}**",
                    color=discord.Color.red()
                )
                
                poster_path = sub_data_item.get('poster_path')
                if poster_path:
                    poster_url = tmdb_client.get_poster_url(poster_path, size="w154")
                    if poster_url:
                        show_embed.set_thumbnail(url=poster_url)
                
                embeds_list.append(show_embed)

            view = SelectionView(ctx, display_results)
            await self.send_response(ctx, content=message_content, embeds=embeds_list, ephemeral=True, wait=True, view=view)
            
            await view.wait()

            if view.selected_result:
                selected_show_to_unsubscribe = view.selected_result
            else:
                await self.send_response(ctx, "Selection timed out or cancelled.", ephemeral=True)
                return

        if not selected_show_to_unsubscribe:
            await self.send_response(ctx, "Could not identify show to unsubscribe from. Please try again.", ephemeral=True)
            return

        show_id_to_remove = selected_show_to_unsubscribe['show_tmdb_id']
        name_of_show_unsubscribed = selected_show_to_unsubscribe['show_name']

        try:
            success = await self.bot.loop.run_in_executor(None, self.db_manager.remove_tv_show_subscription, user_id, show_id_to_remove)
            if success:
                await self.send_response(ctx, f"Successfully unsubscribed from **{name_of_show_unsubscribed}**.", ephemeral=True)
            else:
                await self.send_response(ctx, f"Could not unsubscribe from **{name_of_show_unsubscribed}** due to a database error. Please try again later.", ephemeral=True)
        except Exception as e:
            logger.error(f"Error removing TV subscription for user {user_id} from show {show_id_to_remove} ('{name_of_show_unsubscribed}'): {e}")
            await self.send_response(ctx, f"Sorry, there was an error unsubscribing from '{name_of_show_unsubscribed}'. Please try again later.", ephemeral=True)

    @commands.hybrid_command(name="my_tv_shows", description="Lists your subscribed TV shows.")
    async def my_tv_shows(self, ctx: commands.Context):
        """
        Lists all TV shows you are currently subscribed to.
        """
        user_id = ctx.author.id
        await ctx.defer(ephemeral=True)

        try:
            subscriptions = await self.bot.loop.run_in_executor(None, self.db_manager.get_user_tv_subscriptions, user_id)
        except Exception as e:
            logger.error(f"Error getting subscriptions for user {user_id} in my_tv_shows: {e}")
            if ctx.interaction:
                await ctx.interaction.followup.send("Sorry, there was an error fetching your subscriptions. Please try again later.", ephemeral=True)
            else:
                await ctx.send("Sorry, there was an error fetching your subscriptions. Please try again later.")
            return

        if not subscriptions:
            no_subs_message = "You are not subscribed to any TV shows. Use `/tv_subscribe` to add some!"
            if ctx.interaction:
                await ctx.interaction.followup.send(no_subs_message, ephemeral=True)
            else:
                await ctx.send(no_subs_message)
            return

        view = MyTVShowsPaginatorView(user_id=user_id, all_subs=subscriptions, bot_instance=self.bot)
        try:
            await view.start(ctx, ephemeral=True)
        except Exception as e:
            logger.error(f"Error starting MyTVShowsPaginatorView for user {user_id}: {e}")
            fallback_msg = "Sorry, an unexpected error occurred while displaying your shows."
            if ctx.interaction:
                try:
                    await ctx.interaction.followup.send(fallback_msg, ephemeral=True)
                except discord.InteractionResponded:
                    await ctx.edit_original_response(content=fallback_msg, view=None, embed=None)
            else:
                await ctx.send(fallback_msg)

    @commands.hybrid_command(name="tv_info", description="Get detailed information about a TV show.")
    @discord.app_commands.describe(show_name="The name of the TV show to get information for")
    @discord.app_commands.autocomplete(show_name=tv_autocomplete)
    async def tv_info(self, ctx: commands.Context, *, show_name: str):
        """
        Fetches and displays detailed information about a specific TV show from TMDB.
        """
        await ctx.defer(ephemeral=True)

        try:
            search_results = await self.bot.loop.run_in_executor(None, tmdb_client.search_tv_shows, show_name)
        except TMDBConnectionError:
            await self.send_response(ctx, "Could not connect to TMDB. Please check your internet connection.", ephemeral=True)
            return
        except TMDBAPIError:
            await self.send_response(ctx, "TMDB service error. Please try again later.", ephemeral=True)
            return
        except Exception as e:
            logger.error(f"Error searching for TV show '{show_name}' in tv_info: {e}")
            await self.send_response(ctx, f"Sorry, there was an error searching for '{show_name}'. Please try again later.", ephemeral=True)
            return

        if not search_results:
            await self.send_response(ctx, f"No shows found for '{show_name}'.", ephemeral=True)
            return

        selected_show_tmdb_search_data = None

        if len(search_results) == 1:
            selected_show_tmdb_search_data = search_results[0]
        elif len(search_results) > 1:
            exact_matches = [s for s in search_results if s.get('name', '').lower() == show_name.lower()]
            if len(exact_matches) == 1:
                 selected_show_tmdb_search_data = exact_matches[0]
            else:
                display_results = search_results[:5]
                embeds_list = []
                message_content = "Multiple shows found. Please select the show you want info for:"

                for i, show_data_item in enumerate(display_results):
                    year_str = show_data_item.get('first_air_date')
                    year = year_str[:4] if year_str and len(year_str) >= 4 else 'N/A'
                    
                    show_embed = discord.Embed(
                        description=f"{NUMBER_EMOJIS[i]} **{show_data_item['name']} ({year})**",
                        color=discord.Color.green()
                    )
                    
                    poster_path = show_data_item.get('poster_path')
                    if poster_path:
                        poster_url = tmdb_client.get_poster_url(poster_path, size="w154")
                        if poster_url:
                            show_embed.set_thumbnail(url=poster_url)
                    
                    embeds_list.append(show_embed)

                view = SelectionView(ctx, display_results)
                await self.send_response(ctx, content=message_content, embeds=embeds_list, ephemeral=True, wait=True, view=view)
                
                await view.wait()

                if view.selected_result:
                    selected_show_tmdb_search_data = view.selected_result
                else:
                    await self.send_response(ctx, "Selection timed out or cancelled.", ephemeral=True)
                    return
        
        if not selected_show_tmdb_search_data or 'id' not in selected_show_tmdb_search_data:
            await self.send_response(ctx, "Could not determine the show to fetch details for. Please try again.", ephemeral=True)
            return

        show_id = selected_show_tmdb_search_data['id']

        try:
            full_show_details = await self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, show_id, "credits,keywords,external_ids,content_ratings")
        except TMDBConnectionError:
            await self.send_response(ctx, "Could not connect to TMDB to fetch details. Please try again later.", ephemeral=True)
            return
        except TMDBAPIError:
            await self.send_response(ctx, "TMDB service error while fetching details. Please try again later.", ephemeral=True)
            return
        except Exception as e:
            logger.error(f"Error fetching full details for show ID {show_id} in tv_info: {e}")
            await self.send_response(ctx, f"Sorry, there was an error fetching detailed information for '{selected_show_tmdb_search_data['name']}'. Please try again later.", ephemeral=True)
            return

        if not full_show_details:
            await self.send_response(ctx, f"Could not retrieve detailed information for '{selected_show_tmdb_search_data['name']}'.", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"📺 {full_show_details.get('name', 'N/A')}",
            description=full_show_details.get('overview', 'No overview available.'),
            color=discord.Color.teal()
        )

        if full_show_details.get('poster_path'):
            embed.set_thumbnail(url=tmdb_client.get_poster_url(full_show_details['poster_path']))

        status = full_show_details.get('status', 'N/A')
        show_type = full_show_details.get('type', 'N/A')
        first_air = full_show_details.get('first_air_date', 'N/A')
        last_air = full_show_details.get('last_air_date', 'N/A')
        embed.add_field(name="Status", value=status, inline=True)
        embed.add_field(name="Type", value=show_type, inline=True)
        embed.add_field(name="First Aired", value=first_air, inline=True)
        embed.add_field(name="Last Aired", value=last_air, inline=True)
        
        num_seasons = full_show_details.get('number_of_seasons', 'N/A')
        num_episodes = full_show_details.get('number_of_episodes', 'N/A')
        embed.add_field(name="Seasons", value=str(num_seasons), inline=True)
        embed.add_field(name="Episodes", value=str(num_episodes), inline=True)

        genres = [genre['name'] for genre in full_show_details.get('genres', [])]
        if genres:
            embed.add_field(name="Genres", value=", ".join(genres), inline=False)

        networks = [net['name'] for net in full_show_details.get('networks', [])]
        if networks:
            embed.add_field(name="Networks", value=", ".join(networks), inline=False)

        vote_avg = full_show_details.get('vote_average')
        vote_count = full_show_details.get('vote_count')
        if vote_avg is not None and vote_count is not None:
            embed.add_field(name="Rating (TMDB)", value=f"{vote_avg:.1f}/10 ({vote_count:,} votes)", inline=True)

        if full_show_details.get('homepage'):
            embed.add_field(name="Homepage", value=f"[Link]({full_show_details['homepage']})", inline=True)
        
        tmdb_id = full_show_details.get('id')
        if tmdb_id:
            embed.add_field(name="TMDB Page", value=f"[Link](https://www.themoviedb.org/tv/{tmdb_id})", inline=True)

        next_ep_data = full_show_details.get('next_episode_to_air')
        if next_ep_data:
            ep_name = next_ep_data.get('name', 'TBA')
            ep_season = next_ep_data.get('season_number', 'S?')
            ep_num = next_ep_data.get('episode_number', 'E?')
            ep_air_date = next_ep_data.get('air_date', 'Unknown date')
            next_ep_str = f"S{ep_season:02d}E{ep_num:02d} - {ep_name} (Airs: {ep_air_date})"
            embed.add_field(name="Next Episode", value=next_ep_str, inline=False)
        
        last_ep_data = full_show_details.get('last_episode_to_air')
        if last_ep_data and (not next_ep_data or last_ep_data['id'] != next_ep_data.get('id')):
            ep_name = last_ep_data.get('name', 'TBA')
            ep_season = last_ep_data.get('season_number', 'S?')
            ep_num = last_ep_data.get('episode_number', 'E?')
            ep_air_date = last_ep_data.get('air_date', 'Unknown date')
            last_ep_str = f"S{ep_season:02d}E{ep_num:02d} - {ep_name} (Aired: {ep_air_date})"
            embed.add_field(name="Last Episode Aired", value=last_ep_str, inline=False)

        embed.set_footer(text="Data provided by TMDB.")
        
        try:
            await self.send_response(ctx, embed=embed, ephemeral=True)
        except discord.HTTPException as e:
            logger.error(f"Error sending tv_info embed for {show_id}: {e}")
            await self.send_response(ctx, "Failed to send the detailed information embed. It might be too large.", ephemeral=True)
        except Exception as e:
            logger.error(f"Unexpected error sending tv_info for {show_id}: {e}")
            await self.send_response(ctx, "An unexpected error occurred while displaying TV show info.", ephemeral=True)

    @commands.hybrid_command(name="tv_schedule", description="Displays your upcoming TV show episode schedule.")
    @discord.app_commands.describe(days="Number of days ahead to show schedule (any positive number). Default is 7.")
    async def tv_schedule(self, ctx: commands.Context, days: int = 7):
        """
        Displays a personalized schedule of upcoming TV episodes for the shows
        a user is subscribed to, within the specified number of days (default 7).
        """
        try:
            days = int(days or 7)
        except Exception:
            days = 7
        if days < 1:
            await self.send_response(ctx, "Please provide a positive number of days (e.g., 7).", ephemeral=True)
            return

        user_id = ctx.author.id
        logger.info(f"tv_schedule: Generating schedule for user_id: {user_id}, days: {days}")
        await ctx.defer(ephemeral=True)

        try:
            subscriptions = await self.bot.loop.run_in_executor(None, self.db_manager.get_user_tv_subscriptions, user_id)
        except Exception as e:
            logger.error(f"Error getting subscriptions for user {user_id} in tv_schedule: {e}")
            await self.send_response(ctx, "Sorry, there was an error fetching your subscriptions. Please try again later.", ephemeral=True)
            return

        if not subscriptions:
            logger.info(f"tv_schedule: No subscriptions found for user {user_id}.")
            await self.send_response(ctx, "You are not subscribed to any TV shows. Use `/tv_subscribe` to add some!", ephemeral=True)
            return

        today = date.today()
        schedule_end_date = today + timedelta(days=days)

        upcoming_episodes_by_date = {}
        tvmaze_sem = asyncio.Semaphore(SCHEDULE_FETCH_CONCURRENCY)
        tmdb_sem = asyncio.Semaphore(TMDB_FETCH_CONCURRENCY)

        async def _fetch_one(sub: dict) -> list[dict]:
            show_id = sub['show_tmdb_id']
            show_name_stored = sub['show_name']
            tvmaze_id = sub.get('show_tvmaze_id')
            logger.debug(f"tv_schedule: Processing subscription user {user_id}, show_id: {show_id}, tvmaze_id: {tvmaze_id}, name: {show_name_stored}")

            found_episodes: list[dict] = []

            # 1. Try TVMaze (shares the 10-min cache with check_new_episodes)
            if tvmaze_id:
                async with tvmaze_sem:
                    try:
                        tvmaze_details = await self.bot.loop.run_in_executor(
                            None, tvmaze_client.get_show_details, tvmaze_id, ['nextepisode', 'previousepisode']
                        )
                        if tvmaze_details and isinstance(tvmaze_details.get('_embedded'), dict):
                            embedded = tvmaze_details['_embedded']
                            show_name_display = tvmaze_details.get('name', show_name_stored)
                            parsed_episodes: list[dict] = []
                            seen_ep_keys: set[tuple] = set()
                            for ep in (embedded.get('previousepisode'), embedded.get('nextepisode')):
                                if not isinstance(ep, dict):
                                    continue
                                air_date_str = ep.get('airdate')
                                if not air_date_str:
                                    continue
                                try:
                                    ep_air_date = datetime.strptime(air_date_str, '%Y-%m-%d').date()
                                except (ValueError, TypeError):
                                    continue
                                if not (today <= ep_air_date < schedule_end_date):
                                    continue
                                ep_key = (ep.get('id'), ep.get('season'), ep.get('number'), air_date_str)
                                if ep_key in seen_ep_keys:
                                    continue
                                seen_ep_keys.add(ep_key)
                                parsed_episodes.append({
                                    'show_name': show_name_display,
                                    'season_number': ep.get('season'),
                                    'episode_number': ep.get('number'),
                                    'episode_name': ep.get('name') or 'TBA',
                                    'air_date_obj': ep_air_date
                                })
                            found_episodes.extend(parsed_episodes)
                    except Exception as e:
                        logger.error(f"TVMaze schedule fetch failed for {show_id}: {e}")

            if found_episodes:
                return found_episodes

            # 2. Fallback to TMDB when TVMaze finds no episode in the requested window
            # (covers missing IDs, errors, and shows where TMDB has an air date TVMaze lacks or differs on).
            async with tmdb_sem:
                try:
                    show_details_tmdb = await self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, show_id)
                    logger.debug(f"tv_schedule: TMDB details for show_id {show_id} (user {user_id}): {show_details_tmdb}")

                    if show_details_tmdb and show_details_tmdb.get('next_episode_to_air'):
                        next_ep = show_details_tmdb['next_episode_to_air']
                        logger.debug(f"tv_schedule: Found next_episode_to_air for show_id {show_id} (user {user_id}): {next_ep.get('air_date')}")
                        air_date_str = next_ep.get('air_date')

                        if air_date_str:
                            try:
                                ep_air_date = datetime.strptime(air_date_str, '%Y-%m-%d').date()
                                if today <= ep_air_date < schedule_end_date:
                                    episode_info = {
                                        'show_name': show_details_tmdb.get('name', show_name_stored),
                                        'season_number': next_ep.get('season_number'),
                                        'episode_number': next_ep.get('episode_number'),
                                        'episode_name': next_ep.get('name') or 'TBA',
                                        'air_date_obj': ep_air_date
                                    }
                                    found_episodes.append(episode_info)
                                    logger.debug(f"tv_schedule: Added episode {episode_info.get('episode_name')} for show {show_id} (user {user_id}) on {ep_air_date} to schedule.")
                            except ValueError:
                                logger.warning(f"Could not parse air_date '{air_date_str}' for show ID {show_id} (user {user_id})")
                            except Exception as e_inner:
                                logger.error(f"Error processing episode for show ID {show_id} (user {user_id}): {e_inner}")
                    elif show_details_tmdb:
                        logger.debug(f"tv_schedule: No 'next_episode_to_air' data in TMDB details for show_id {show_id} (user {user_id}). Details: {show_details_tmdb}")
                    else:
                        logger.warning(f"tv_schedule: Received no TMDB details (None) for show_id {show_id} (user {user_id}).")

                except TMDBError as e:
                    logger.error(f"tv_schedule: TMDB Error fetching details for show ID {show_id}: {e}")
                except Exception as e:
                    logger.error(f"Generic error fetching/processing show ID {show_id} (user {user_id}) in tv_schedule: {e}")

            return found_episodes

        per_show_results = await asyncio.gather(*(_fetch_one(sub) for sub in subscriptions))
        for episode_list in per_show_results:
            for episode_info in episode_list:
                ep_air_date = episode_info['air_date_obj']
                upcoming_episodes_by_date.setdefault(ep_air_date, []).append(episode_info)

        if not upcoming_episodes_by_date:
            logger.info(f"tv_schedule: No upcoming episodes found for user {user_id}. Sending corresponding message.")
            await self.send_response(ctx, f"✨ No episodes for your subscribed shows are scheduled to air in the next {days} days.", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"🗓️ Your TV Schedule - Next {days} Days",
            color=discord.Color.teal()
        )
        embed.set_footer(text="All times are based on original air dates from TMDB/TVMaze.")

        sorted_dates = sorted(upcoming_episodes_by_date.keys())

        for air_date_obj in sorted_dates:
            episodes_on_this_date = sorted(upcoming_episodes_by_date[air_date_obj], key=lambda x: x['show_name'])
            
            date_header = ""
            if air_date_obj == today:
                date_header = f"Today, {air_date_obj.strftime('%B %d')}"
            elif air_date_obj == today + timedelta(days=1):
                date_header = f"Tomorrow, {air_date_obj.strftime('%B %d')}"
            else:
                date_header = air_date_obj.strftime('%A, %B %d') 

            episodes_text_list = []
            for ep_info in episodes_on_this_date:
                episode_display = f"**{ep_info['show_name']}** - {self._format_episode_label(ep_info)} \"{ep_info['episode_name']}\""
                episodes_text_list.append(episode_display)

            field_value = "\n".join(episodes_text_list)
            if len(field_value) > 1024:
                field_value = field_value[:1021] + "..."

            embed.add_field(name=date_header, value=field_value, inline=False)

        try:
            await self.send_response(ctx, embed=embed, ephemeral=True)
        except discord.HTTPException as e:
            logger.error(f"Error sending schedule embed for user {user_id}: {e}")
            await self.send_response(ctx, "There was an issue displaying your schedule. The embed might be too large.", ephemeral=True)
        except Exception as e:
            logger.error(f"Unexpected error sending schedule for user {user_id}: {e}")
            await self.send_response(ctx, "An unexpected error occurred while displaying your schedule.", ephemeral=True)

    async def _fetch_monthly_schedule(self, user_id: int, year: int, month: int) -> typing.List[dict]:
        """
        Fetches all upcoming/scheduled episodes for the user's subscriptions in the given calendar month.
        Returns a sorted list of episode dicts.
        """
        try:
            subscriptions = await self.bot.loop.run_in_executor(None, self.db_manager.get_user_tv_subscriptions, user_id)
        except Exception as e:
            logger.error(f"Error fetching subscriptions for user {user_id} in monthly schedule: {e}")
            return []

        if not subscriptions:
            return []

        _, num_days = calendar.monthrange(year, month)
        month_start = date(year, month, 1)
        month_end = date(year, month, num_days)

        tvmaze_sem = asyncio.Semaphore(SCHEDULE_FETCH_CONCURRENCY)
        tmdb_sem = asyncio.Semaphore(TMDB_FETCH_CONCURRENCY)

        async def _fetch_one(sub: dict) -> list[dict]:
            show_id = sub['show_tmdb_id']
            show_name = sub['show_name']
            tvmaze_id = sub.get('show_tvmaze_id')

            show_episodes: list[dict] = []

            # 1. TVMaze
            if tvmaze_id:
                async with tvmaze_sem:
                    try:
                        all_eps = await self.bot.loop.run_in_executor(None, tvmaze_client.get_show_episodes, tvmaze_id)
                        if isinstance(all_eps, list) and len(all_eps) > 0:
                            parsed_episodes: list[dict] = []
                            for ep in all_eps:
                                if not isinstance(ep, dict):
                                    continue
                                airdate_str = ep.get('airdate')
                                if not airdate_str:
                                    continue
                                try:
                                    ep_date = datetime.strptime(airdate_str, "%Y-%m-%d").date()
                                    if month_start <= ep_date <= month_end:
                                        parsed_episodes.append({
                                            'show_name': show_name,
                                            'show_id': show_id,
                                            'season_number': ep.get('season', 0),
                                            'episode_number': ep.get('number', 0),
                                            'episode_name': ep.get('name') or 'TBA',
                                            'air_date': airdate_str,
                                            'air_date_obj': ep_date,
                                            'air_datetime_utc': ep.get('airstamp'),
                                            'rating': (ep.get('rating') or {}).get('average'),
                                            'source': 'TVMaze'
                                        })
                                except (ValueError, TypeError):
                                    pass
                            show_episodes.extend(parsed_episodes)
                    except Exception as e:
                        logger.debug(f"TVMaze monthly fetch error for show {show_id}: {e}")

            # 2. TMDB fallback when TVMaze finds no episodes in the target month
            if not show_episodes:
                async with tmdb_sem:
                    try:
                        details = await self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, show_id)
                        if details:
                            for key in ('next_episode_to_air', 'last_episode_to_air'):
                                ep = details.get(key)
                                if isinstance(ep, dict) and ep.get('air_date'):
                                    try:
                                        ep_date = datetime.strptime(ep['air_date'], "%Y-%m-%d").date()
                                        if month_start <= ep_date <= month_end:
                                            show_episodes.append({
                                                'show_name': details.get('name', show_name),
                                                'show_id': show_id,
                                                'season_number': ep.get('season_number', 0),
                                                'episode_number': ep.get('episode_number', 0),
                                                'episode_name': ep.get('name') or 'TBA',
                                                'air_date': ep['air_date'],
                                                'air_date_obj': ep_date,
                                                'air_datetime_utc': None,
                                                'rating': ep.get('vote_average'),
                                                'source': 'TMDB'
                                            })
                                    except (ValueError, TypeError):
                                        pass
                    except Exception as e:
                        logger.debug(f"TMDB monthly fetch error for show {show_id}: {e}")

            return show_episodes

        per_show_results = await asyncio.gather(*(_fetch_one(sub) for sub in subscriptions))
        episodes = [ep for show_eps in per_show_results for ep in show_eps]

        # Deduplicate episodes by (show_name, season_number, episode_number, air_date)
        unique_episodes = {}
        for ep in episodes:
            key = (ep['show_name'], ep['season_number'], ep['episode_number'], ep['air_date'])
            if key not in unique_episodes:
                unique_episodes[key] = ep

        sorted_episodes = sorted(unique_episodes.values(), key=lambda x: (x['air_date_obj'], x.get('air_datetime_utc') or ''))
        return sorted_episodes

    @staticmethod
    def _build_monthly_schedule_message(
        year: int, month: int, episodes: typing.List[dict]
    ) -> dict[str, discord.Embed | discord.File]:
        month_name = calendar.month_name[month]
        title = f"🗓️ TV Show Calendar: {month_name} {year}"
        embed = discord.Embed(
            title=title,
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )

        if not episodes:
            embed.description = f"No new episodes scheduled for your tracked TV shows in **{month_name} {year}**."
            embed.set_footer(text="Data provided by TVMaze & TMDB")
            return {"embed": embed}

        embed.description = f"Found **{len(episodes)}** episode(s) airing in **{month_name} {year}** across your subscriptions."

        # Group by air_date_obj
        episodes_by_date = {}
        for ep in episodes:
            d = ep['air_date_obj']
            if d not in episodes_by_date:
                episodes_by_date[d] = []
            episodes_by_date[d].append(ep)

        for ep_date, ep_list in episodes_by_date.items():
            date_header = f"📅 {ep_date.strftime('%A, %b %d')}"
            lines = []
            for ep in ep_list:
                s_num = ep['season_number']
                e_num = ep['episode_number']
                ep_code = f"S{s_num:02d}E{e_num:02d}" if (s_num and e_num) else ""
                ep_name = f" \"{ep['episode_name']}\"" if ep['episode_name'] and ep['episode_name'] != 'TBA' else ""
                lines.append(f"• **{ep['show_name']}** {ep_code}{ep_name}")

            field_val = "\n".join(lines)
            embed.add_field(name=date_header, value=field_val, inline=False)

        embed.set_footer(text=f"Monthly Digest • {len(episodes)} total episodes • Data by TVMaze & TMDB")
        if len(embed.fields) <= 25 and len(embed) <= 6000 and all(len(field.value) <= 1024 for field in embed.fields):
            return {"embed": embed}

        calendar_sections = [f"# {title}"]
        calendar_sections.extend(f"## {field.name}\n{field.value}" for field in embed.fields)
        calendar_file = discord.File(
            io.BytesIO("\n\n".join(calendar_sections).encode("utf-8")),
            filename=f"tv-calendar-{year}-{month:02d}.md",
        )
        embed.clear_fields()
        embed.description += "\n\nThe full release calendar is attached."
        return {"embed": embed, "file": calendar_file}

    @commands.hybrid_command(name="tv_monthly", description="Displays all TV episodes airing in a given month for your subscribed shows.")
    @discord.app_commands.describe(
        month="Month to display: 'current', 'next', or YYYY-MM (e.g. 2026-09). Defaults to current month."
    )
    async def tv_monthly(self, ctx: commands.Context, month: typing.Optional[str] = "current"):
        """
        Displays a monthly release calendar for your subscribed TV shows.
        """
        await ctx.defer(ephemeral=True)
        user_id = ctx.author.id

        now = datetime.now(timezone.utc)
        target_year = now.year
        target_month = now.month

        if month:
            m_clean = month.strip().lower()
            if m_clean in ("next", "nastepny", "kolejny"):
                target_month += 1
                if target_month > 12:
                    target_month = 1
                    target_year += 1
            elif m_clean not in ("current", "ten", "biezacy", "now", "this"):
                # Try parsing YYYY-MM or MM
                try:
                    if "-" in m_clean:
                        parts = m_clean.split("-")
                        target_year = int(parts[0])
                        target_month = int(parts[1])
                    else:
                        target_month = int(m_clean)
                except Exception:
                    await self.send_response(ctx, "Invalid month format. Please use `current`, `next`, or `YYYY-MM` (e.g. `2026-09`).", ephemeral=True)
                    return

        if not (1 <= target_month <= 12 and 1900 <= target_year <= 2100):
            await self.send_response(ctx, "Invalid month or year specified.", ephemeral=True)
            return

        episodes = await self._fetch_monthly_schedule(user_id, target_year, target_month)
        message = self._build_monthly_schedule_message(target_year, target_month, episodes)
        if ctx.interaction:
            await ctx.interaction.followup.send(ephemeral=True, **message)
        else:
            await ctx.send(**message)

    @commands.hybrid_command(name="tv_trending", description="Shows trending TV shows from TMDB.")
    @discord.app_commands.describe(time_window="Time window for trending: 'day' or 'week'. Defaults to 'week'.")
    async def tv_trending(self, ctx: commands.Context, time_window: str = 'week'):
        """
        Displays a list of currently trending TV shows from TMDB.
        """
        await ctx.defer(ephemeral=False)

        if time_window.lower() not in ['day', 'week']:
            await self.send_response(ctx, "Invalid time window. Please use 'day' or 'week'.", ephemeral=True)
            return

        try:
            trending_shows = await self.bot.loop.run_in_executor(None, tmdb_client.get_trending_tv_shows, time_window.lower())
        except TMDBConnectionError:
            await self.send_response(ctx, "Could not connect to TMDB. Please check your internet connection.", ephemeral=True)
            return
        except TMDBAPIError:
            await self.send_response(ctx, "TMDB service error. Please try again later.", ephemeral=True)
            return
        except Exception as e:
            logger.error(f"Error fetching trending TV shows (window: {time_window}): {e}")
            await self.send_response(ctx, f"Sorry, there was an error fetching trending shows. Please try again later.", ephemeral=True)
            return

        if not trending_shows:
            await self.send_response(ctx, f"No trending shows found for the '{time_window}' window at the moment.", ephemeral=True)
            return

        title_time_window = "Day" if time_window.lower() == 'day' else "Week"
        embed = discord.Embed(
            title=f"🔥 Trending TV Shows This {title_time_window}",
            color=discord.Color.orange()
        )

        if trending_shows[0].get('poster_path'):
            thumbnail_url = tmdb_client.get_poster_url(trending_shows[0]['poster_path'], size="w185")
            if thumbnail_url:
                embed.set_thumbnail(url=thumbnail_url)
        
        embed.set_footer(text=f"Top {len(trending_shows[:10])} shows from TMDB | Data for {time_window.capitalize()}")

        for i, show in enumerate(trending_shows[:10]):
            show_id = show.get('id')
            name = show.get('name', 'N/A')
            first_air_date = show.get('first_air_date', '')
            year = first_air_date[:4] if first_air_date and len(first_air_date) >=4 else 'N/A'
            overview = show.get('overview', 'No overview available.')
            rating = show.get('vote_average', 0.0)
            
            max_overview_length = 150
            if len(overview) > max_overview_length:
                overview = overview[:max_overview_length-3] + "..."

            tmdb_url = f"https://www.themoviedb.org/tv/{show_id}" if show_id else "#"
            
            field_name = f"{i+1}. {name} ({year}) ⭐ {rating:.1f}/10"
            field_value = f"[View on TMDB]({tmdb_url})\n{overview}"
            
            embed.add_field(name=field_name, value=field_value, inline=False)

        try:
            await self.send_response(ctx, embed=embed)
        except discord.HTTPException as e:
            logger.error(f"Error sending trending shows embed: {e}")
            await self.send_response(ctx, "Sorry, there was an error displaying the trending shows.", ephemeral=True)
        except Exception as e:
            logger.error(f"Unexpected error sending trending shows: {e}")
            await self.send_response(ctx, "An unexpected error occurred.", ephemeral=True)

    @tasks.loop(minutes=30)
    async def check_new_episodes(self):
        """Background task to check for new episodes of subscribed shows."""
        logger.info("Running check_new_episodes task...")
        all_subscriptions = await self.bot.loop.run_in_executor(None, self.db_manager.get_all_tv_subscriptions)

        if not all_subscriptions:
            logger.info("No active TV subscriptions to check.")
            return

        now_utc = datetime.now(timezone.utc)
        today_utc = now_utc.date()
        window_start_utc = now_utc - timedelta(days=7)

        for user_id_str, user_subs in all_subscriptions.items():
            try:
                user_id = int(user_id_str)
                user = await self.bot.fetch_user(user_id)
                if not user:
                    logger.warning(f"Could not fetch user {user_id}. Skipping their subscriptions.")
                    continue
            except ValueError:
                logger.warning(f"Invalid user_id format '{user_id_str}' in subscriptions. Skipping.")
                continue
            except discord.NotFound:
                logger.warning(f"User {user_id} not found. Removing their subscriptions or marking as inactive might be needed.")
                continue
            except discord.HTTPException as e:
                logger.warning(f"HTTP error fetching user {user_id}: {e}. Skipping their subscriptions for this cycle.")
                continue
            except Exception as e:
                logger.error(f"Unexpected error fetching user {user_id}: {e}. Skipping.")
                continue

            seen_show_keys_in_cycle = set()
            for sub in user_subs:
                if 'show_tmdb_id' not in sub or 'show_name' not in sub:
                    user_id_for_log = sub.get('user_id', 'Unknown User')
                    malformed_sub_info = {k: v for k, v in sub.items() if k != 'user_id'}
                    logger.warning(f"Skipping malformed TV show subscription for user {user_id_for_log}: {malformed_sub_info}. Missing 'show_tmdb_id' or 'show_name'.")
                    continue

                show_id = sub['show_tmdb_id']
                show_name_stored = sub['show_name']
                tvmaze_id = sub.get('show_tvmaze_id')
                poster_path = sub.get('poster_path')

                # Avoid duplicate checks for the same show within the same user cycle
                dedup_key = tvmaze_id or show_id or show_name_stored.strip().lower()
                if dedup_key in seen_show_keys_in_cycle:
                    continue
                seen_show_keys_in_cycle.add(dedup_key)

                # 1. Attempt to resolve TVMaze ID if missing
                if not tvmaze_id:
                    try:
                         tmdb_details = await self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, show_id, "external_ids")
                         if tmdb_details and 'external_ids' in tmdb_details:
                             ext_ids = tmdb_details['external_ids']
                             imdb_id = ext_ids.get('imdb_id')
                             tvdb_id = ext_ids.get('tvdb_id')
                             
                             tvmaze_show = None
                             if imdb_id:
                                 tvmaze_show = await self.bot.loop.run_in_executor(None, tvmaze_client.lookup_show_by_imdb, imdb_id)
                             if not tvmaze_show and tvdb_id:
                                 tvmaze_show = await self.bot.loop.run_in_executor(None, tvmaze_client.lookup_show_by_thetvdb, tvdb_id)
                             
                             if tvmaze_show:
                                 tvmaze_id = tvmaze_show.get('id')
                                 # Update DB
                                 await self.bot.loop.run_in_executor(None, self.db_manager.update_tv_subscription_tvmaze_id, user_id, show_id, tvmaze_id)
                                 logger.info(f"Resolved TVMaze ID {tvmaze_id} for subscription user {user_id}, show {show_id}")
                    except Exception as e:
                        logger.error(f"Failed to resolve TVMaze ID for show {show_id} during check: {e}")

                episodes_to_notify = []
                used_source = "TMDB"
                actual_show_name_display = show_name_stored
                tmdb_show_details = None # Cache for poster if needed

                # 2. Try TVMaze if ID available
                if tvmaze_id:
                    try:
                        tvmaze_details = await self.bot.loop.run_in_executor(None, tvmaze_client.get_show_details, tvmaze_id, ['nextepisode', 'previousepisode'])
                        if tvmaze_details:
                            used_source = "TVMaze"
                            actual_show_name_display = tvmaze_details.get('name', show_name_stored)
                            
                            embedded = tvmaze_details.get('_embedded') if isinstance(tvmaze_details.get('_embedded'), dict) else {}
                            check_full_list = False
                            
                            # Check if we should fetch the full episode list
                            # We fetch if there's indication of recent activity to catch batch releases
                            if 'nextepisode' in embedded and embedded['nextepisode']:
                                n_release_dt = self._get_episode_release_dt_utc(embedded['nextepisode'])
                                if n_release_dt:
                                    # Fetch the full list if the next episode is upcoming within 24h
                                    # or already released within the lookback window (catches batch drops
                                    # before TVMaze rotates nextepisode -> previousepisode).
                                    if window_start_utc <= n_release_dt <= (now_utc + timedelta(hours=24)):
                                        check_full_list = True
                                else:
                                    n_air_date = embedded['nextepisode'].get('airdate')
                                    if n_air_date:
                                        try:
                                            n_date = datetime.strptime(n_air_date, '%Y-%m-%d').date()
                                            if (today_utc - timedelta(days=7)) <= n_date <= today_utc:
                                                check_full_list = True
                                        except ValueError:
                                            pass

                            if not check_full_list and 'previousepisode' in embedded and embedded['previousepisode']:
                                p_release_dt = self._get_episode_release_dt_utc(embedded['previousepisode'])
                                if p_release_dt:
                                    if window_start_utc <= p_release_dt <= now_utc:
                                        check_full_list = True
                                else:
                                    p_air_date = embedded['previousepisode'].get('airdate')
                                    if p_air_date:
                                        try:
                                            p_date = datetime.strptime(p_air_date, '%Y-%m-%d').date()
                                            if (today_utc - timedelta(days=7)) <= p_date <= today_utc:
                                                check_full_list = True
                                        except ValueError:
                                            pass
                            
                            potential_episodes = []
                            if check_full_list:
                                # Fetch all episodes to catch batch drops
                                all_episodes = await self.bot.loop.run_in_executor(None, tvmaze_client.get_show_episodes, tvmaze_id)
                                if all_episodes:
                                    potential_episodes = all_episodes
                            else:
                                # Just check the embedded ones if no recent activity detected (saves API calls)
                                if 'nextepisode' in embedded: potential_episodes.append(embedded['nextepisode'])
                                if 'previousepisode' in embedded: potential_episodes.append(embedded['previousepisode'])
                            
                            for ep in potential_episodes:
                                if not ep: continue
                                ep_id = ep.get('id')
                                air_date_str = ep.get('airdate')
                                
                                if not air_date_str: continue
                                try:
                                    air_date_obj = datetime.strptime(air_date_str, '%Y-%m-%d').date()
                                    
                                    # Notify only once the episode has actually released.
                                    # Prefer TVMaze `airstamp` (precise) over `airdate` (date-only).
                                    release_dt_utc = self._get_episode_release_dt_utc(ep)

                                    should_check = False
                                    if release_dt_utc:
                                        if window_start_utc <= release_dt_utc <= now_utc:
                                            should_check = True
                                    else:
                                        # Fallback for missing airstamp: keep a small "missed" window,
                                        # but avoid notifying for future dates.
                                        if (today_utc - timedelta(days=7)) <= air_date_obj <= today_utc:
                                            # Still date-only, but better than notifying for future.
                                            should_check = True
                                    
                                    if should_check:
                                        ep_season = ep.get('season', 0)
                                        ep_num = ep.get('number', 0)
                                        ep_key = f"tvmaze:{ep_id}" if ep_id is not None else None
                                        already_notified = False

                                        # Multi-layer check 1: Check in-memory sub['last_notified_episode_details']
                                        last_notified = sub.get('last_notified_episode_details')
                                        if isinstance(last_notified, dict):
                                            ln_season = last_notified.get('season_number')
                                            ln_num = last_notified.get('episode_number')
                                            ln_id = last_notified.get('id')
                                            if (isinstance(ep_season, int) and isinstance(ep_num, int) and ep_season > 0 and ep_num > 0 and ln_season == ep_season and ln_num == ep_num) or (ep_id is not None and ln_id == ep_id):
                                                already_notified = True

                                        # Multi-layer check 2: Check by episode key
                                        if not already_notified and ep_key:
                                            already_notified = await self.bot.loop.run_in_executor(
                                                None, self.db_manager.has_user_been_notified_for_episode, user_id, show_id, ep_key
                                            )

                                        # Multi-layer check 3: Check by season / episode number
                                        if not already_notified and isinstance(ep_season, int) and isinstance(ep_num, int) and ep_season > 0 and ep_num > 0:
                                            already_notified_by_num = await self.bot.loop.run_in_executor(
                                                None, self.db_manager.has_user_been_notified_for_episode_by_number, user_id, show_id, ep_season, ep_num
                                            )
                                            if already_notified_by_num:
                                                already_notified = True

                                        if not already_notified:
                                            if not any(e['id'] == ep_id for e in episodes_to_notify):
                                                air_datetime_utc = release_dt_utc.isoformat().replace("+00:00", "Z") if release_dt_utc else None
                                                normalized_ep = {
                                                    'id': ep_id,
                                                    'name': ep.get('name', 'TBA'),
                                                    'season_number': ep.get('season', 0),
                                                    'episode_number': ep.get('number', 0),
                                                    'air_date': air_date_str,
                                                    'air_datetime_utc': air_datetime_utc,
                                                    'vote_average': (ep.get('rating') or {}).get('average'),
                                                    'source': 'TVMaze'
                                                }
                                                episodes_to_notify.append(normalized_ep)
                                except ValueError: pass

                    except Exception as e:
                        logger.error(f"TVMaze check failed for show {show_id} (TVMaze {tvmaze_id}): {e}")
                        used_source = "TMDB" # Fallback

                # 3. Fallback to TMDB (or if TVMaze ID not found)
                if used_source == "TMDB":
                    try:
                        show_details_tmdb = await self.bot.loop.run_in_executor(None, tmdb_client.get_show_details, show_id)
                        tmdb_show_details = show_details_tmdb

                        if not show_details_tmdb:
                            logger.warning(f"Could not fetch details for show ID {show_id} ({show_name_stored}). Skipping.")
                            continue
                        
                        actual_show_name_display = show_details_tmdb.get('name', show_name_stored)

                        # NOTE: We intentionally do NOT notify based on TMDB `next_episode_to_air` because it is date-only
                        # and tends to cause premature "new episode" alerts earlier in the day.
                        last_aired_ep = show_details_tmdb.get('last_episode_to_air')
                        if last_aired_ep and last_aired_ep.get('air_date') and last_aired_ep.get('id'):
                            try:
                                last_aired_date_obj = datetime.strptime(last_aired_ep['air_date'], '%Y-%m-%d').date()
                                if (today_utc - timedelta(days=7)) <= last_aired_date_obj <= today_utc:
                                    ep_season = last_aired_ep.get('season_number', 0)
                                    ep_num = last_aired_ep.get('episode_number', 0)
                                    tmdb_ep_id = last_aired_ep.get('id')
                                    already_notified = False

                                    # Multi-layer check 1: Check in-memory sub['last_notified_episode_details']
                                    last_notified = sub.get('last_notified_episode_details')
                                    if isinstance(last_notified, dict):
                                        ln_season = last_notified.get('season_number')
                                        ln_num = last_notified.get('episode_number')
                                        ln_id = last_notified.get('id')
                                        if (isinstance(ep_season, int) and isinstance(ep_num, int) and ep_season > 0 and ep_num > 0 and ln_season == ep_season and ln_num == ep_num) or (tmdb_ep_id is not None and ln_id == tmdb_ep_id):
                                            already_notified = True

                                    if not already_notified:
                                        already_notified = await self.bot.loop.run_in_executor(
                                            None, 
                                            self.db_manager.has_user_been_notified_for_episode, 
                                            user_id, 
                                            show_id, 
                                            f"tmdb:{tmdb_ep_id}"
                                        )

                                    if not already_notified and isinstance(ep_season, int) and isinstance(ep_num, int) and ep_season > 0 and ep_num > 0:
                                        already_notified_by_num = await self.bot.loop.run_in_executor(
                                            None, self.db_manager.has_user_been_notified_for_episode_by_number, user_id, show_id, ep_season, ep_num
                                        )
                                        if already_notified_by_num:
                                            already_notified = True

                                    if not already_notified:
                                        if not any(ep.get('id') == last_aired_ep.get('id') for ep in episodes_to_notify):
                                            episodes_to_notify.append({**last_aired_ep, 'source': 'TMDB'})
                            except ValueError: pass
                    except Exception as e:
                        logger.error(f"TMDB fallback check failed for show {show_id}: {e}")

                if episodes_to_notify:
                    episodes_to_notify.sort(key=self._episode_numbers)
                    
                    embed = None
                    is_multi = len(episodes_to_notify) > 1
                    
                    # Common data (poster, show name)
                    poster_url = None
                    if tmdb_show_details and tmdb_show_details.get('poster_path'):
                        poster_url = tmdb_client.get_poster_url(tmdb_show_details['poster_path'], size="w185")
                    elif poster_path:
                        poster_url = tmdb_client.get_poster_url(poster_path, size="w185")

                    if is_multi:
                        embed = discord.Embed(
                            title=f"📺 New Episodes Alert: {actual_show_name_display}",
                            description=f"**{len(episodes_to_notify)} new episodes** have aired!",
                            color=discord.Color.green()
                        )
                        if poster_url:
                            embed.set_thumbnail(url=poster_url)
                        
                        for ep in episodes_to_notify[:25]: # Limit to 25 fields to avoid error
                            ep_name = ep.get('name', 'TBA')
                            ep_air_date = self._format_air_datetime_for_embed(ep)
                            
                            embed.add_field(
                                name=self._format_episode_label(ep),
                                value=f"\"{ep_name}\"\n{ep_air_date}",
                                inline=True
                            )
                        
                        if len(episodes_to_notify) > 25:
                            embed.set_footer(text=f"And {len(episodes_to_notify) - 25} more... | Data provided by {episodes_to_notify[0].get('source', 'Unknown')}")
                        else:
                            embed.set_footer(text=f"Data provided by {episodes_to_notify[0].get('source', 'Unknown')}")
                            
                    else:
                        # Single episode logic (preserved style)
                        ep = episodes_to_notify[0]
                        ep_name = ep.get('name', 'Episode Name TBA')
                        episode_label = self._format_episode_label(ep)
                        ep_air_date_str = self._format_air_datetime_for_embed(ep)
                        source = ep.get('source', 'Unknown')
                        
                        embed = discord.Embed(
                            title=f"📺 New Episode Alert: {actual_show_name_display}",
                            description=f"**{episode_label} - \"{ep_name}\"** has aired!",
                            color=discord.Color.green()
                        )
                        embed.add_field(name="Release", value=ep_air_date_str, inline=True)
                        
                        vote_avg = ep.get('vote_average')
                        if vote_avg and isinstance(vote_avg, (int, float)) and vote_avg > 0:
                            embed.add_field(name="Episode Rating", value=f"{vote_avg:.1f}/10", inline=True)
                        
                        if poster_url:
                            embed.set_thumbnail(url=poster_url)
                        
                        embed.set_footer(text=f"Data provided by {source}")

                    # Send Notification
                    try:
                        await user.send(embed=embed)
                        logger.info(f"Sent notification for {len(episodes_to_notify)} episodes of '{actual_show_name_display}' to user {user_id}.")
                        
                        # Log all sent notifications
                        for ep in episodes_to_notify:
                            ep_id = ep.get('id')
                            ep_season = ep.get('season_number', 0)
                            ep_num = ep.get('episode_number', 0)
                            ep_source = (ep.get("source") or "TMDB")
                            if str(ep_source).lower() == "tvmaze":
                                ep_id_key = f"tvmaze:{ep_id}"
                            else:
                                ep_id_key = f"tmdb:{ep_id}"
                            
                            await self.bot.loop.run_in_executor(
                                None, 
                                self.db_manager.add_sent_episode_notification,
                                user_id,
                                show_id, 
                                ep_id_key,
                                ep_season if isinstance(ep_season, int) else 0,
                                ep_num if isinstance(ep_num, int) else 0
                            )
                        logger.info(f"Logged {len(episodes_to_notify)} sent notifications for User {user_id}, Show {show_id}.")

                    except discord.Forbidden:
                        logger.warning(f"Could not send DM to user {user_id} (DM disabled or bot blocked).")
                        continue
                    except discord.HTTPException as e:
                        logger.error(f"HTTP error sending episode DM to user {user_id}: {e}")
                        continue
                    except Exception as e:
                        logger.error(f"Error sending episode notification to user {user_id}: {e}")
                        continue

                    # Update last notified episode detail (mostly for display in pagination)
                    # We should prefer to store TMDB-compatible structure if possible, or just generic.
                    # The paginator uses this to display "Last Notified: ...".
                    def _last_notified_sort_key(ep: dict) -> tuple[str, int, int]:
                        ts = "1900-01-01"
                        if isinstance(ep, dict):
                            dt = ep.get("air_datetime_utc")
                            if isinstance(dt, str) and dt:
                                ts = dt
                            else:
                                d = ep.get("air_date")
                                if isinstance(d, str) and d:
                                    ts = d
                            return (ts, *self._episode_numbers(ep))
                        return (ts, -1, -1)

                    most_recent_episode = max(episodes_to_notify, key=_last_notified_sort_key)
                    sub['last_notified_episode_details'] = most_recent_episode
                    await self.bot.loop.run_in_executor(None, self.db_manager.update_last_notified_episode_details, user_id, show_id, most_recent_episode)
                    logger.info(f"Updated last notified episode for user {user_id}, show {show_id}.")

    @check_new_episodes.before_loop
    async def before_check_new_episodes(self):
        await self.bot.wait_until_ready()
        logger.info("TVShows check_new_episodes task is ready; loop starting.")

    @tasks.loop(hours=1)
    async def check_monthly_tv_digest(self):
        """
        Checks once per hour whether it is 09:00 AM on the 1st of the month in the user's
        local timezone, and automatically delivers a monthly TV release calendar DM.
        """
        try:
            all_subs = await self.bot.loop.run_in_executor(None, self.db_manager.get_all_tv_subscriptions)
            if not all_subs:
                return

            now_utc = datetime.now(timezone.utc)

            for user_id_str in all_subs:
                try:
                    user_id = int(user_id_str)
                    # Check user preference: tv_monthly_digest (default True)
                    is_enabled = await self.bot.loop.run_in_executor(
                        None, self.db_manager.get_user_preference, user_id, "tv_monthly_digest", True
                    )
                    if is_enabled is False or str(is_enabled).lower() in ("false", "off", "0", "no"):
                        continue

                    # Get user timezone
                    tz_name = await self.bot.loop.run_in_executor(
                        None, self.db_manager.get_user_preference, user_id, "timezone", "Europe/Warsaw"
                    )
                    user_tz = tzinfo_from_name(tz_name)
                    user_local_now = now_utc.astimezone(user_tz)

                    # Trigger only on the 1st of the month at or after 09:00 local time
                    if user_local_now.day != 1 or user_local_now.hour < 9:
                        continue

                    current_period_key = f"{user_local_now.year}-{user_local_now.month:02d}"

                    # Check if already sent for this month
                    last_sent = await self.bot.loop.run_in_executor(
                        None, self.db_manager.get_user_preference, user_id, "last_sent_tv_monthly_digest", None
                    )
                    if last_sent == current_period_key:
                        continue

                    # Fetch upcoming episodes for current month
                    episodes = await self._fetch_monthly_schedule(user_id, user_local_now.year, user_local_now.month)

                    user = self.bot.get_user(user_id)
                    if not user:
                        try:
                            user = await self.bot.fetch_user(user_id)
                        except Exception:
                            user = None

                    if user:
                        try:
                            message = self._build_monthly_schedule_message(user_local_now.year, user_local_now.month, episodes)
                            await user.send(**message)
                            logger.info(f"Sent monthly TV digest for {current_period_key} to user {user_id}.")
                            await self.bot.loop.run_in_executor(
                                None, self.db_manager.set_user_preference, user_id, "last_sent_tv_monthly_digest", current_period_key
                            )
                        except discord.Forbidden:
                            logger.warning(f"Cannot send monthly TV digest to user {user_id} (DMs disabled).")
                        except Exception as e:
                            logger.error(f"Error sending monthly TV digest DM to user {user_id}: {e}")
                except Exception as e:
                    logger.error(f"Error processing monthly TV digest for user {user_id_str}: {e}")

        except Exception as e:
            logger.error(f"Unexpected error in check_monthly_tv_digest loop: {e}")

    @check_monthly_tv_digest.before_loop
    async def before_check_monthly_tv_digest(self):
        await self.bot.wait_until_ready()
        logger.info("TVShows check_monthly_tv_digest task is ready; loop starting.")

async def setup(bot):
    await bot.add_cog(TVShows(bot, db_manager=bot.db_manager))
