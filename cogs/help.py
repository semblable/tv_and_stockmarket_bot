import discord
from discord.ext import commands
import re
from typing import Iterable, Optional, Sequence, List, Tuple

class MyCustomHelpCommand(commands.HelpCommand):
    def __init__(self):
        super().__init__(
            command_attrs={
                "help": "Shows this help message about commands.",
                "aliases": ["h", "commands"]
            }
        )
        self.color = discord.Color.blurple()  # Default embed color
        self._max_field_value_len = 1024
        self._max_fields = 25

    def _chunk_lines(self, lines: List[str], max_len: int) -> List[str]:
        """
        Join lines into chunks, each <= max_len (Discord embed field limit is 1024).
        """
        chunks: List[str] = []
        current: List[str] = []
        current_len = 0

        for line in lines:
            # Worst-case safety: if a single line is too long, hard-truncate it.
            if len(line) > max_len:
                line = line[: max(0, max_len - 1)] + "…"

            added_len = len(line) + (1 if current else 0)  # newline if not first in chunk
            if current and current_len + added_len > max_len:
                chunks.append("\n".join(current))
                current = [line]
                current_len = len(line)
            else:
                current.append(line)
                current_len += added_len

        if current:
            chunks.append("\n".join(current))
        return chunks

    def _add_lines_as_fields(
        self,
        embed: discord.Embed,
        base_name: str,
        lines: List[str],
        *,
        inline: bool = False,
    ) -> Tuple[bool, bool]:
        """
        Add a potentially long list of lines as one-or-more embed fields.

        Returns (added_any, truncated_due_to_field_limit)
        """
        if not lines:
            return False, False

        chunks = self._chunk_lines(lines, self._max_field_value_len)
        truncated = False
        added_any = False

        total = len(chunks)
        for idx, value in enumerate(chunks, start=1):
            if len(embed.fields) >= self._max_fields:
                truncated = True
                break
            name = base_name if total == 1 else f"{base_name} ({idx}/{total})"
            field_name = name[:256]
            # Discord caps total embed size at 6000 chars; keep headroom for footer.
            if len(embed) + len(field_name) + len(value) > 5800:
                truncated = True
                break
            embed.add_field(name=field_name, value=value, inline=inline)
            added_any = True

        return added_any, truncated

    def _iter_app_commands(self) -> Iterable[discord.app_commands.Command]:
        """
        Iterate all registered application commands (including commands inside groups).
        """
        tree_cmds: Sequence[discord.app_commands.Command] = self.context.bot.tree.get_commands()  # type: ignore[assignment]
        for cmd in tree_cmds:
            yield cmd
            if isinstance(cmd, discord.app_commands.Group):
                yield from self._iter_app_group_commands(cmd)

    def _iter_app_group_commands(self, group: discord.app_commands.Group) -> Iterable[discord.app_commands.Command]:
        for cmd in group.commands:
            yield cmd
            if isinstance(cmd, discord.app_commands.Group):
                yield from self._iter_app_group_commands(cmd)

    def _find_app_command(self, query: str) -> Optional[discord.app_commands.Command]:
        """
        Best-effort lookup for an application command by name or qualified name.
        Accepts 'weather', '/weather', or group qualified names like 'admin ban'.
        """
        q = (query or "").strip()
        if not q:
            return None
        q = q.lstrip("/").strip()
        q_lower = q.lower()
        q_lower_spaces = re.sub(r"\s+", " ", q_lower).strip()
        q_lower_underscores = q_lower_spaces.replace(" ", "_")

        for cmd in self._iter_app_commands():
            name = getattr(cmd, "name", "")
            qualified = getattr(cmd, "qualified_name", name)
            if not name:
                continue
            if name.lower() == q_lower_spaces:
                return cmd
            if qualified.lower() == q_lower_spaces:
                return cmd
            if qualified.lower().replace(" ", "_") == q_lower_underscores:
                return cmd
        return None

    def _format_app_command_usage(self, app_cmd: discord.app_commands.Command) -> str:
        qualified = getattr(app_cmd, "qualified_name", app_cmd.name)
        params = getattr(app_cmd, "parameters", []) or []
        parts = [f"/{qualified}"]
        for p in params:
            p_name = getattr(p, "name", "param")
            required = bool(getattr(p, "required", False))
            parts.append(f"<{p_name}>" if required else f"[{p_name}]")
        return " ".join(parts)

    async def _send_app_command_help(self, app_cmd: discord.app_commands.Command):
        """
        Render help for a slash-only command (or any app command).
        """
        qualified = getattr(app_cmd, "qualified_name", app_cmd.name)
        embed = discord.Embed(title=f"Help: /{qualified}", color=self.color)
        embed.description = getattr(app_cmd, "description", None) or "No detailed help available."
        embed.add_field(name="Usage", value=f"`{self._format_app_command_usage(app_cmd)}`", inline=False)

        params = getattr(app_cmd, "parameters", []) or []
        if params:
            param_lines: List[str] = []
            for p in params:
                p_name = getattr(p, "name", "param")
                p_desc = getattr(p, "description", None) or "No description."
                p_req = "Required" if bool(getattr(p, "required", False)) else "Optional"
                param_lines.append(f"**`{p_name}`** ({p_req}): {p_desc}")
            self._add_lines_as_fields(embed, "Parameters", param_lines, inline=False)

        binding = getattr(app_cmd, "binding", None)
        if binding and hasattr(binding, "qualified_name"):
            embed.set_footer(text=f"Category: {binding.qualified_name} • Slash command")
        else:
            embed.set_footer(text="Slash command")

        await self.get_destination().send(embed=embed)

    def get_command_signature(self, command):
        prefix = self.context.prefix
        # command.signature provides the parameters part of the signature
        if command.signature:
            return f"{prefix}{command.qualified_name} {command.signature}"
        return f"{prefix}{command.qualified_name}"

    async def send_bot_help(self, mapping):
        ctx = self.context
        embed = discord.Embed(title="TV, Stocks & Assistant Bot — Help", color=self.color)
        description_parts = [
            "**Welcome!** I can help with entertainment tracking, stocks, reminders, productivity, and more.",
            "",
            "**Highlights:**",
            "- **TV & Movies**: subscriptions + reminders, trending, info lookups",
            "- **Stocks**: quotes, tracking, alerts, charts, portfolio view",
            "- **Weather**: `/weather` + optional scheduled DMs (see `settings`)",
            "- **Reminders & Productivity**: one-off/repeating reminders, todos, habits, stats",
            "- **Books & Games**: author subscriptions, reading progress, game lookups",
            "",
            f"Use `{ctx.prefix}help <command>` for details on a specific command.",
            f"Use `{ctx.prefix}help <CategoryName>` for a category.",
            f"Tip: you can also type `/` in chat to browse slash commands.",
        ]
        embed.description = "\n".join(description_parts)

        listed_command_names = set() # To avoid listing hybrid commands twice
        truncated_any = False

        for cog, commands_in_cog in mapping.items():
            filtered_commands = await self.filter_commands(commands_in_cog, sort=True)
            if not filtered_commands:
                continue

            cog_name = cog.qualified_name if cog else "General Commands"
            command_list_text: List[str] = []
            for command in filtered_commands:
                if isinstance(command, commands.HybridCommand):
                    listed_command_names.add(command.name)
                
                # Use command.description (from decorator) or short_doc (first line of docstring)
                desc = command.description or command.short_doc or ""
                desc_line = desc.splitlines()[0] if desc else "" # Take first line for brevity
                
                entry = f"`{ctx.prefix}{command.name}`"
                if desc_line:
                    entry += f" - {desc_line}"
                command_list_text.append(entry)
            
            if command_list_text:
                _, truncated = self._add_lines_as_fields(embed, cog_name, command_list_text, inline=False)
                truncated_any = truncated_any or truncated

        # List pure slash commands (those not already listed as hybrid)
        app_commands = self.context.bot.tree.get_commands()
        pure_app_command_list_text: List[str] = []
        if app_commands:
            for app_cmd in app_commands:
                if app_cmd.name not in listed_command_names and isinstance(app_cmd, discord.app_commands.Command):
                    desc = app_cmd.description if app_cmd.description else "No description."
                    pure_app_command_list_text.append(f"`/{app_cmd.name}` - {desc.splitlines()[0]}")
            
            if pure_app_command_list_text:
                 _, truncated = self._add_lines_as_fields(embed, "Application Commands (Slash-Only)", pure_app_command_list_text, inline=False)
                 truncated_any = truncated_any or truncated

        if not embed.fields:
            embed.description = "No callable commands found."
        elif truncated_any:
            embed.set_footer(text=f"List truncated due to Discord embed limits. Use `{ctx.prefix}help <CategoryName>` for the full list.")
        
        await self.get_destination().send(embed=embed)

    async def send_command_help(self, command):
        ctx = self.context
        embed = discord.Embed(title=f"Help: {ctx.prefix}{command.qualified_name}", color=self.color)
        
        # Description (from docstring/help attribute, fallback to decorator description)
        help_text = command.help or command.description or "No detailed help available."
        embed.description = help_text

        embed.add_field(name="Usage", value=f"`{self.get_command_signature(command)}`", inline=False)

        if command.aliases:
            embed.add_field(name="Aliases", value=", ".join([f"`{ctx.prefix}{alias}`" for alias in command.aliases]), inline=False)
        
        # Parameters for Hybrid Commands (from @app_commands.describe)
        if isinstance(command, commands.HybridCommand) and command.app_command and command.app_command.parameters:
            param_details = []
            for param in command.app_command.parameters:
                p_name = param.name
                p_desc = param.description if param.description else "No specific description."
                p_req = "Required" if param.required else "Optional"
                param_details.append(f"**`{p_name}`** ({p_req}): {p_desc}")
            if param_details:
                embed.add_field(name="Parameters", value="\n".join(param_details), inline=False)
        
        if command.cog_name:
            embed.set_footer(text=f"Category: {command.cog_name}")

        await self.get_destination().send(embed=embed)

    async def send_cog_help(self, cog):
        ctx = self.context
        embed = discord.Embed(title=f"{cog.qualified_name} Commands", color=self.color)
        if cog.description:
            embed.description = cog.description

        filtered_commands = await self.filter_commands(cog.get_commands(), sort=True)
        command_list_text: List[str] = []
        if filtered_commands:
            for command in filtered_commands:
                desc = command.description or command.short_doc or ""
                desc_line = desc.splitlines()[0] if desc else ""
                entry = f"`{ctx.prefix}{command.name}`"
                if desc_line:
                    entry += f" - {desc_line}"
                command_list_text.append(entry)

        # Slash-only commands bound to this cog (defined with @app_commands.command inside the cog)
        slash_only_lines: List[str] = []
        for app_cmd in self._iter_app_commands():
            if not isinstance(app_cmd, discord.app_commands.Command):
                continue
            if getattr(app_cmd, "binding", None) is cog:
                desc = getattr(app_cmd, "description", None) or "No description."
                slash_only_lines.append(f"`/{getattr(app_cmd, 'qualified_name', app_cmd.name)}` - {desc.splitlines()[0]}")

        truncated_any = False
        if command_list_text:
            _, truncated = self._add_lines_as_fields(embed, "Commands", command_list_text, inline=False)
            truncated_any = truncated_any or truncated
        if slash_only_lines:
            _, truncated = self._add_lines_as_fields(embed, "Slash Commands", slash_only_lines, inline=False)
            truncated_any = truncated_any or truncated

        if not command_list_text and not slash_only_lines:
            final_desc = (embed.description + "\n" if embed.description else "") + "No commands in this category."
            embed.description = final_desc
        elif truncated_any:
            embed.set_footer(text=f"List truncated due to Discord embed limits. Use `{ctx.prefix}help <command>` for details.")
        await self.get_destination().send(embed=embed)

    async def send_group_help(self, group):
        ctx = self.context
        embed = discord.Embed(title=f"Help: {ctx.prefix}{group.qualified_name} (Group)", color=self.color)
        
        help_text = group.help or group.description or "No detailed help available for this command group."
        embed.description = help_text

        embed.add_field(name="Usage", value=f"`{self.get_command_signature(group)}`", inline=False)

        if group.aliases:
            embed.add_field(name="Aliases", value=", ".join([f"`{ctx.prefix}{alias}`" for alias in group.aliases]), inline=False)

        subcommands = await self.filter_commands(group.commands, sort=True)
        if subcommands:
            sub_list_text: List[str] = []
            for cmd in subcommands:
                desc = cmd.description or cmd.short_doc or ""
                desc_line = desc.splitlines()[0] if desc else ""
                entry = f"`{ctx.prefix}{cmd.qualified_name}`" # Use qualified_name for subcommands
                if desc_line:
                    entry += f" - {desc_line}"
                sub_list_text.append(entry)
            added, truncated = self._add_lines_as_fields(embed, "Subcommands", sub_list_text, inline=False)
            if added and truncated:
                embed.set_footer(text=f"List truncated due to Discord embed limits. Use `{ctx.prefix}help {group.qualified_name} <subcommand>`.")
        
        if group.cog_name:
            embed.set_footer(text=f"Category: {group.cog_name}")

        await self.get_destination().send(embed=embed)
        
    async def send_error_message(self, error):
        # If the user asked for help on a slash-only command (e.g. `!help weather`),
        # the base resolver won't find it as a prefix command. Try app commands before erroring out.
        error_text = str(error)
        m = re.search(r'"(.+?)"', error_text)
        if m:
            query = m.group(1)
            app_cmd = self._find_app_command(query)
            if app_cmd:
                await self._send_app_command_help(app_cmd)
                return

        embed = discord.Embed(title="Help Error", description=error_text, color=discord.Color.red())
        await self.get_destination().send(embed=embed)


def _iter_tree_commands(bot: commands.Bot) -> Iterable[discord.app_commands.Command | discord.app_commands.Group]:
    for cmd in bot.tree.get_commands():
        yield cmd
        if isinstance(cmd, discord.app_commands.Group):
            for child in cmd.walk_commands():
                yield child


def _resolve_app_cmd_category(cmd: discord.app_commands.Command | discord.app_commands.Group) -> str:
    binding = getattr(cmd, "binding", None)
    if binding and hasattr(binding, "qualified_name"):
        return binding.qualified_name
    if isinstance(cmd, discord.app_commands.Group):
        for child in cmd.walk_commands():
            child_binding = getattr(child, "binding", None)
            if child_binding and hasattr(child_binding, "qualified_name"):
                return child_binding.qualified_name
    return "General"


def build_slash_help_embed(bot: commands.Bot, topic: Optional[str] = None) -> discord.Embed:
    """Build a Discord embed for the `/help [topic]` slash command."""
    helper = MyCustomHelpCommand()
    color = helper.color
    q = (topic or "").strip()

    if q:
        q_clean = q.lstrip("/").strip()[:100]
        q_lower = re.sub(r"\s+", " ", q_clean).lower()
        q_underscores = q_lower.replace(" ", "_")

        # 1. Match a cog/category name (case-insensitive)
        for cog_name, cog in bot.cogs.items():
            if cog_name.lower() == q_lower or cog.qualified_name.lower() == q_lower:
                embed = discord.Embed(title=f"{cog.qualified_name} Commands", color=color)
                if cog.description:
                    embed.description = cog.description
                lines: List[str] = []
                seen: set[str] = set()
                seen_groups: set[str] = set()
                for app_cmd in _iter_tree_commands(bot):
                    if isinstance(app_cmd, discord.app_commands.Group):
                        if _resolve_app_cmd_category(app_cmd) == cog.qualified_name:
                            seen_groups.add(getattr(app_cmd, "qualified_name", app_cmd.name))
                        continue
                    if getattr(app_cmd, "binding", None) is cog:
                        qn = getattr(app_cmd, "qualified_name", app_cmd.name)
                        if qn in seen:
                            continue
                        seen.add(qn)
                        desc = (getattr(app_cmd, "description", None) or "No description.").splitlines()[0]
                        lines.append(f"`/{qn}` - {desc}")
                for cmd in sorted(cog.get_commands(), key=lambda c: c.qualified_name):
                    if cmd.hidden or cmd.qualified_name in seen or cmd.qualified_name in seen_groups:
                        continue
                    seen.add(cmd.qualified_name)
                    desc = (cmd.description or cmd.short_doc or "").splitlines()[0]
                    prefix = "/" if isinstance(cmd, (commands.HybridCommand, commands.HybridGroup)) else "!"
                    entry = f"`{prefix}{cmd.qualified_name}`"
                    if desc:
                        entry += f" - {desc}"
                    lines.append(entry)
                if lines:
                    _, truncated = helper._add_lines_as_fields(embed, "Commands", lines, inline=False)
                    if truncated:
                        embed.set_footer(text="List truncated due to Discord embed limits. Use /help <command> for details.")
                else:
                    embed.description = (embed.description + "\n" if embed.description else "") + "No commands in this category."
                return embed

        # 2. Match an app command or group: prioritize exact qualified_name before leaf name fallback
        tree_cmds = list(_iter_tree_commands(bot))
        matched_app_cmd = None
        for app_cmd in tree_cmds:
            qn = getattr(app_cmd, "qualified_name", app_cmd.name)
            if qn.lower() == q_lower or qn.lower().replace(" ", "_") == q_underscores:
                matched_app_cmd = app_cmd
                break
        if matched_app_cmd is None:
            for app_cmd in tree_cmds:
                if app_cmd.name.lower() == q_lower:
                    matched_app_cmd = app_cmd
                    break

        if matched_app_cmd is not None:
            qn = getattr(matched_app_cmd, "qualified_name", matched_app_cmd.name)
            if isinstance(matched_app_cmd, discord.app_commands.Group):
                embed = discord.Embed(title=f"Help: /{qn} (Group)", color=color)
                embed.description = getattr(matched_app_cmd, "description", None) or "Command group."
                sub_lines: List[str] = []
                for child in sorted(matched_app_cmd.walk_commands(), key=lambda c: getattr(c, "qualified_name", c.name)):
                    cqn = getattr(child, "qualified_name", child.name)
                    cdesc = (getattr(child, "description", None) or "No description.").splitlines()[0]
                    sub_lines.append(f"`/{cqn}` - {cdesc}")
                if sub_lines:
                    helper._add_lines_as_fields(embed, "Subcommands", sub_lines, inline=False)
                cat = _resolve_app_cmd_category(matched_app_cmd)
                if cat != "General":
                    embed.set_footer(text=f"Category: {cat}")
                return embed

            embed = discord.Embed(title=f"Help: /{qn}", color=color)
            embed.description = getattr(matched_app_cmd, "description", None) or "No detailed help available."
            embed.add_field(name="Usage", value=f"`{helper._format_app_command_usage(matched_app_cmd)}`", inline=False)
            params = getattr(matched_app_cmd, "parameters", []) or []
            if params:
                param_lines: List[str] = []
                for p in params:
                    p_name = getattr(p, "name", "param")
                    p_desc = getattr(p, "description", None) or "No description."
                    p_req = "Required" if bool(getattr(p, "required", False)) else "Optional"
                    param_lines.append(f"**`{p_name}`** ({p_req}): {p_desc}")
                helper._add_lines_as_fields(embed, "Parameters", param_lines, inline=False)
            cat = _resolve_app_cmd_category(matched_app_cmd)
            if cat != "General":
                embed.set_footer(text=f"Category: {cat}")
            return embed

        # 3. Match a prefix command
        prefix_cmd = bot.get_command(q_clean)
        if prefix_cmd and not prefix_cmd.hidden:
            embed = discord.Embed(title=f"Help: !{prefix_cmd.qualified_name}", color=color)
            embed.description = prefix_cmd.help or prefix_cmd.description or "No detailed help available."
            usage = f"!{prefix_cmd.qualified_name} {prefix_cmd.signature}".strip()
            embed.add_field(name="Usage", value=f"`{usage}`", inline=False)
            if prefix_cmd.cog_name:
                embed.set_footer(text=f"Category: {prefix_cmd.cog_name}")
            return embed

        safe_q = q_clean.replace("`", "'")
        return discord.Embed(
            title="Help — Not Found",
            description=f"No command or category named `{safe_q}` was found. Run `/help` to see all categories.",
            color=discord.Color.red(),
        )

    # Default overview embed
    embed = discord.Embed(title="TV, Stocks & Assistant Bot — Help", color=color)
    embed.description = "\n".join(
        [
            "**Welcome!** I can help with entertainment tracking, stocks, weather, power outages, reminders, and productivity.",
            "",
            "Use `/help topic:<category>` or `/help topic:<command>` for full details.",
        ]
    )

    by_category: dict[str, List[str]] = {}
    for top_cmd in sorted(bot.tree.get_commands(), key=lambda c: c.name):
        cat = _resolve_app_cmd_category(top_cmd)
        desc = (getattr(top_cmd, "description", None) or "").splitlines()[0]
        label = f"`/{top_cmd.name}`" + (f" — {desc}" if desc else "")
        by_category.setdefault(cat, []).append(label)

    truncated_any = False
    for cat in sorted(by_category):
        _, truncated = helper._add_lines_as_fields(embed, cat, by_category[cat], inline=False)
        truncated_any = truncated_any or truncated

    if not embed.fields:
        embed.description = "No slash commands are currently registered."
    elif truncated_any:
        embed.set_footer(text="List truncated due to Discord embed limits. Use /help topic:<Category> for the full list.")

    return embed


# No setup(bot) function needed here if we import and assign in bot.py directly.
