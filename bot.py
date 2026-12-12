from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import random
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Optional

import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
DATABASE_PATH = os.getenv("DATABASE_PATH", "guybot.sqlite3")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("guybot")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True


def utcnow() -> float:
    return datetime.now(timezone.utc).timestamp()


async def db_execute(sql: str, params: tuple = ()) -> int:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        cursor = await db.execute(sql, params)
        await db.commit()
        return cursor.rowcount


async def db_one(sql: str, params: tuple = ()):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        return await cursor.fetchone()


async def db_all(sql: str, params: tuple = ()):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        return await cursor.fetchall()


async def set_setting(guild_id: int, key: str, value: Optional[str]) -> None:
    if value is None:
        await db_execute("DELETE FROM settings WHERE guild_id=? AND key=?", (guild_id, key))
    else:
        await db_execute("INSERT INTO settings(guild_id,key,value) VALUES(?,?,?) ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value", (guild_id, key, value))


async def get_setting(guild_id: int, key: str) -> Optional[str]:
    row = await db_one("SELECT value FROM settings WHERE guild_id=? AND key=?", (guild_id, key))
    return row["value"] if row else None


def hebrew_embed(title: str, description: Optional[str] = None, color: discord.Color = discord.Color.blurple()) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))


def parse_duration(value: str) -> Optional[int]:
    match = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", value.lower())
    if not match:
        return None
    amount = int(match.group(1))
    seconds = amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    return seconds if 10 <= seconds <= 31_536_000 else None


def is_staff(member: discord.Member, role_id: Optional[int]) -> bool:
    return member.guild_permissions.manage_guild or member.guild_permissions.administrator or (role_id is not None and any(role.id == role_id for role in member.roles))


class GuyBot(commands.Bot):
    async def setup_hook(self) -> None:
        async with aiosqlite.connect(DATABASE_PATH) as db:
            await db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS settings(guild_id INTEGER NOT NULL,key TEXT NOT NULL,value TEXT,PRIMARY KEY(guild_id,key));
                CREATE TABLE IF NOT EXISTS tickets(channel_id INTEGER PRIMARY KEY,guild_id INTEGER NOT NULL,user_id INTEGER NOT NULL,claimed_by INTEGER,status TEXT NOT NULL,opened_at REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_open_ticket_per_user ON tickets(guild_id,user_id) WHERE status='open';
                CREATE TABLE IF NOT EXISTS giveaways(message_id INTEGER PRIMARY KEY,guild_id INTEGER NOT NULL,channel_id INTEGER NOT NULL,host_id INTEGER NOT NULL,prize TEXT NOT NULL,winner_count INTEGER NOT NULL,ends_at REAL NOT NULL,status TEXT NOT NULL,winners_json TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE IF NOT EXISTS giveaway_entries(message_id INTEGER NOT NULL,user_id INTEGER NOT NULL,PRIMARY KEY(message_id,user_id));
                CREATE TABLE IF NOT EXISTS drops(message_id INTEGER PRIMARY KEY,guild_id INTEGER NOT NULL,prize TEXT NOT NULL,status TEXT NOT NULL,winner_id INTEGER);
                CREATE TABLE IF NOT EXISTS portfolio_apps(id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id INTEGER NOT NULL,applicant_id INTEGER NOT NULL,images_json TEXT NOT NULL,review_message_id INTEGER,status TEXT NOT NULL,created_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS portfolio_images(app_id INTEGER NOT NULL,position INTEGER NOT NULL,filename TEXT NOT NULL,data BLOB NOT NULL,PRIMARY KEY(app_id,position));
                CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id INTEGER NOT NULL,user_id INTEGER NOT NULL,rating INTEGER NOT NULL,comment TEXT NOT NULL,created_at REAL NOT NULL);
            """)
            await db.commit()
        self.add_view(TicketPanelView())
        self.add_view(TicketControlsView())
        self.add_view(GiveawayView())
        self.add_view(DropView())
        self.add_view(PortfolioReviewView())
        self.add_view(FeedbackPanelView())
        await self.tree.sync()
        self.giveaway_watcher.start()

    async def on_ready(self) -> None:
        log.info("Logged in as %s (%s)", self.user, self.user.id if self.user else "unknown")

    @tasks.loop(seconds=15)
    async def giveaway_watcher(self) -> None:
        rows = await db_all("SELECT message_id FROM giveaways WHERE status='active' AND ends_at<=?", (utcnow(),))
        for row in rows:
            try:
                await finish_giveaway(row["message_id"])
            except Exception:
                log.exception("Unable to finish giveaway %s", row["message_id"])

    @giveaway_watcher.before_loop
    async def before_giveaway_watcher(self) -> None:
        await self.wait_until_ready()


bot = GuyBot(command_prefix="!", intents=intents, help_command=None)


async def send_ephemeral(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


# Welcome system
welcome_group = app_commands.Group(name="welcome", description="הגדרת הודעות קבלת פנים", guild_only=True)


@welcome_group.command(name="setup", description="הגדרת ערוץ, הודעה ותפקיד אוטומטי")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(channel="ערוץ לשליחת הודעות קבלת פנים", message="תבנית אופציונלית: {mention}, {user}, {server}, {count}", role="תפקיד אופציונלי למשתמשים חדשים")
async def welcome_setup(interaction: discord.Interaction, channel: discord.TextChannel, message: Optional[str] = None, role: Optional[discord.Role] = None):
    await set_setting(interaction.guild_id, "welcome_channel", str(channel.id))
    await set_setting(interaction.guild_id, "welcome_message", message)
    await set_setting(interaction.guild_id, "welcome_role", str(role.id) if role else None)
    await send_ephemeral(interaction, "הגדרות קבלת הפנים נשמרו בהצלחה.")


@welcome_group.command(name="test", description="שליחת הודעת קבלת פנים לבדיקה")
@app_commands.checks.has_permissions(manage_guild=True)
async def welcome_test(interaction: discord.Interaction):
    channel_id = await get_setting(interaction.guild_id, "welcome_channel")
    channel = interaction.guild.get_channel(int(channel_id)) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return await send_ephemeral(interaction, "לא הוגדר ערוץ קבלת פנים תקין. השתמשו ב־/welcome setup.")
    await channel.send(embed=make_welcome_embed(interaction.guild, interaction.user))
    await send_ephemeral(interaction, "הודעת בדיקה נשלחה לערוץ שהוגדר.")


def make_welcome_embed(guild: discord.Guild, member: discord.abc.User) -> discord.Embed:
    embed = hebrew_embed(f"ברוכים הבאים ל־{guild.name}!", f"שמחים שהצטרפת, {member.mention} 🎉", discord.Color.green())
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="שם משתמש", value=discord.utils.escape_markdown(member.name), inline=True)
    embed.add_field(name="מספר חברים", value=str(guild.member_count or 0), inline=True)
    embed.add_field(name="מזהה משתמש", value=str(member.id), inline=False)
    embed.set_footer(text="GUY BOT • נוצר על ידי Guy")
    return embed


@bot.event
async def on_member_join(member: discord.Member):
    role_id = await get_setting(member.guild.id, "welcome_role")
    if role_id:
        role = member.guild.get_role(int(role_id))
        if role:
            try:
                await member.add_roles(role, reason="תפקיד אוטומטי בהצטרפות")
            except aiosqlite.IntegrityError:
                await channel.delete(reason="כבר קיימת פנייה פתוחה למשתמש")
                current = await db_one("SELECT channel_id FROM tickets WHERE guild_id=? AND user_id=? AND status='open'", (guild.id, interaction.user.id))
                existing_channel = guild.get_channel(current["channel_id"]) if current else None
                await send_ephemeral(interaction, f"כבר יש לכם פנייה פתוחה: {existing_channel.mention if existing_channel else 'הפנייה הקיימת אינה זמינה'}.")
            except discord.Forbidden:
                log.warning("Missing permission to assign welcome role in guild %s", member.guild.id)
    channel_id = await get_setting(member.guild.id, "welcome_channel")
    channel = member.guild.get_channel(int(channel_id)) if channel_id else None
    if isinstance(channel, discord.TextChannel):
        template = await get_setting(member.guild.id, "welcome_message")
        embed = make_welcome_embed(member.guild, member)
        if template:
            replacements = {
                "{mention}": member.mention,
                "{user}": discord.utils.escape_markdown(member.name),
                "{server}": discord.utils.escape_markdown(member.guild.name),
                "{count}": str(member.guild.member_count or 0),
            }
            text = template[:2000]
            for placeholder, value in replacements.items():
                text = text.replace(placeholder, value)
            await channel.send(content=text, embed=embed, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        else:
            await channel.send(embed=embed)


bot.tree.add_command(welcome_group)


# Tickets
class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="פתיחת פנייה", style=discord.ButtonStyle.primary, custom_id="guybot:ticket:open", emoji="🎫")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return await send_ephemeral(interaction, "ניתן לפתוח פנייה רק בתוך שרת.")
        existing = await db_one("SELECT channel_id FROM tickets WHERE guild_id=? AND user_id=? AND status='open'", (guild.id, interaction.user.id))
        if existing:
            channel = guild.get_channel(existing["channel_id"])
            return await send_ephemeral(interaction, f"כבר יש לכם פנייה פתוחה: {channel.mention if channel else 'הערוץ הקיים אינו זמין'}.")
        staff_id = await get_setting(guild.id, "ticket_staff_role")
        category_id = await get_setting(guild.id, "ticket_category")
        category = guild.get_channel(int(category_id)) if category_id else None
        overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False), interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True), guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True)}
        role = guild.get_role(int(staff_id)) if staff_id else None
        if role:
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_messages=True)
        safe_name = re.sub(r"[^a-z0-9-]", "", interaction.user.name.lower().replace(" ", "-"))[:35] or "member"
        try:
            channel = await guild.create_text_channel(f"ticket-{safe_name}", category=category if isinstance(category, discord.CategoryChannel) else None, overwrites=overwrites, topic=f"פנייה של {interaction.user} ({interaction.user.id})")
            await db_execute("INSERT INTO tickets(channel_id,guild_id,user_id,status,opened_at) VALUES(?,?,?,'open',?)", (channel.id, guild.id, interaction.user.id, utcnow()))
            await channel.send(f"{interaction.user.mention} ברוכים הבאים לפנייה הפרטית שלכם. צוות השרת יענה בהקדם.", view=TicketControlsView())
            await interaction.response.send_message(f"הפנייה נפתחה: {channel.mention}", ephemeral=True)
        except discord.Forbidden:
            await send_ephemeral(interaction, "אין לבוט הרשאה ליצור ערוץ פנייה. בדקו את הרשאות ניהול הערוצים.")


class TicketControlsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="לקיחת אחריות", style=discord.ButtonStyle.success, custom_id="guybot:ticket:claim", emoji="🙋")
    async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await send_ephemeral(interaction, "הפעולה זמינה רק בתוך שרת.")
        row = await db_one("SELECT * FROM tickets WHERE channel_id=? AND status='open'", (interaction.channel_id,))
        role_id = await get_setting(interaction.guild_id, "ticket_staff_role")
        if not row or not is_staff(interaction.user, int(role_id) if role_id else None):
            return await send_ephemeral(interaction, "הפעולה מיועדת לצוות בלבד או שהפנייה כבר נסגרה.")
        await db_execute("UPDATE tickets SET claimed_by=? WHERE channel_id=?", (interaction.user.id, interaction.channel_id))
        await interaction.response.send_message(f"{interaction.user.mention} לקחו אחריות על הפנייה.")

    @discord.ui.button(label="סגירת פנייה", style=discord.ButtonStyle.danger, custom_id="guybot:ticket:close", emoji="🔒")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await send_ephemeral(interaction, "הפעולה זמינה רק בתוך שרת.")
        role_id = await get_setting(interaction.guild_id, "ticket_staff_role")
        if not is_staff(interaction.user, int(role_id) if role_id else None):
            return await send_ephemeral(interaction, "רק צוות השרת יכול לסגור פניות.")
        await close_ticket_channel(interaction.channel, interaction.user, interaction)


async def close_ticket_channel(channel, actor: discord.Member, interaction: Optional[discord.Interaction] = None):
    row = await db_one("SELECT * FROM tickets WHERE channel_id=? AND status='open'", (channel.id,))
    if not row:
        return await send_ephemeral(interaction, "הפנייה כבר נסגרה או שאינה מוכרת לבוט.") if interaction else None
    if interaction:
        await interaction.response.send_message("הפנייה נסגרת. התמליל יישלח ליומן הצוות.", ephemeral=True)
    messages = [message async for message in channel.history(limit=500, oldest_first=True)]
    transcript = "\n".join(f"[{message.created_at:%Y-%m-%d %H:%M:%S}] {message.author} ({message.author.id}): {message.clean_content}" for message in messages)
    log_id = await get_setting(row["guild_id"], "ticket_log_channel")
    log_channel = channel.guild.get_channel(int(log_id)) if log_id else None
    if isinstance(log_channel, discord.TextChannel):
        file = discord.File(io.BytesIO(transcript.encode("utf-8")), filename=f"ticket-{channel.id}.txt")
        embed = hebrew_embed("פנייה נסגרה", f"ערוץ: #{channel.name}\nנפתחה על ידי: <@{row['user_id']}>\nנסגרה על ידי: {actor.mention}", discord.Color.red())
        await log_channel.send(embed=embed, file=file)
    await db_execute("UPDATE tickets SET status='closed' WHERE channel_id=?", (channel.id,))
    await asyncio.sleep(2)
    await channel.delete(reason=f"פנייה נסגרה על ידי {actor}")


ticket_group = app_commands.Group(name="ticket", description="ניהול פניות פרטיות", guild_only=True)


@ticket_group.command(name="setup", description="הגדרת פאנל פניות, צוות ויומן")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(panel_channel="ערוץ לפרסום פאנל הפניות", staff_role="תפקיד הצוות שמנהל פניות", log_channel="ערוץ אופציונלי לתמלילי פניות")
async def ticket_setup(interaction: discord.Interaction, panel_channel: discord.TextChannel, staff_role: discord.Role, log_channel: Optional[discord.TextChannel] = None):
    await set_setting(interaction.guild_id, "ticket_panel_channel", str(panel_channel.id))
    await set_setting(interaction.guild_id, "ticket_staff_role", str(staff_role.id))
    await set_setting(interaction.guild_id, "ticket_log_channel", str(log_channel.id) if log_channel else None)
    await panel_channel.send(embed=hebrew_embed("מרכז הפניות", "לחצו על הכפתור כדי לפתוח פנייה פרטית לצוות."), view=TicketPanelView())
    await send_ephemeral(interaction, "מערכת הפניות הוגדרה והפאנל פורסם.")


@ticket_group.command(name="panel", description="פרסום פאנל הפניות בערוץ שהוגדר")
@app_commands.checks.has_permissions(manage_guild=True)
async def ticket_panel(interaction: discord.Interaction):
    channel_id = await get_setting(interaction.guild_id, "ticket_panel_channel")
    channel = interaction.guild.get_channel(int(channel_id)) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return await send_ephemeral(interaction, "יש להגדיר תחילה את המערכת באמצעות /ticket setup.")
    await channel.send(embed=hebrew_embed("מרכז הפניות", "לחצו על הכפתור כדי לפתוח פנייה פרטית לצוות."), view=TicketPanelView())
    await send_ephemeral(interaction, "פאנל הפניות פורסם.")


async def find_current_ticket(interaction: discord.Interaction):
    return await db_one("SELECT * FROM tickets WHERE channel_id=? AND status='open'", (interaction.channel_id,))


@ticket_group.command(name="close", description="סגירת הפנייה בערוץ הנוכחי")
async def ticket_close(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_ephemeral(interaction, "הפקודה זמינה רק בתוך שרת.")
    row = await find_current_ticket(interaction)
    role_id = await get_setting(interaction.guild_id, "ticket_staff_role")
    if not row or not is_staff(interaction.user, int(role_id) if role_id else None):
        return await send_ephemeral(interaction, "רק צוות יכול לסגור פנייה פתוחה.")
    await close_ticket_channel(interaction.channel, interaction.user, interaction)


@ticket_group.command(name="claim", description="לקיחת אחריות על הפנייה הנוכחית")
async def ticket_claim(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_ephemeral(interaction, "הפקודה זמינה רק בתוך שרת.")
    role_id = await get_setting(interaction.guild_id, "ticket_staff_role")
    row = await find_current_ticket(interaction)
    if not row or not is_staff(interaction.user, int(role_id) if role_id else None):
        return await send_ephemeral(interaction, "רק צוות יכול לקחת אחריות על פנייה פתוחה.")
    await db_execute("UPDATE tickets SET claimed_by=? WHERE channel_id=?", (interaction.user.id, interaction.channel_id))
    await interaction.response.send_message(f"{interaction.user.mention} לקחו אחריות על הפנייה.")


bot.tree.add_command(ticket_group)


# Giveaways
class GiveawayView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="השתתפות בהגרלה", style=discord.ButtonStyle.primary, custom_id="guybot:giveaway:join", emoji="🎉")
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await db_one("SELECT status FROM giveaways WHERE message_id=?", (interaction.message.id,))
        if not row or row["status"] != "active":
            return await send_ephemeral(interaction, "ההגרלה כבר הסתיימה.")
        try:
            await db_execute("INSERT INTO giveaway_entries(message_id,user_id) VALUES(?,?)", (interaction.message.id, interaction.user.id))
            await send_ephemeral(interaction, "נרשמתם להגרלה בהצלחה! בהצלחה 🍀")
        except aiosqlite.IntegrityError:
            await send_ephemeral(interaction, "אתם כבר משתתפים בהגרלה.")


async def finish_giveaway(message_id: int, forced: bool = False) -> str:
    row = await db_one("SELECT * FROM giveaways WHERE message_id=?", (message_id,))
    if not row or row["status"] != "active":
        return "ההגרלה אינה פעילה."
    if not forced and row["ends_at"] > utcnow():
        return "ההגרלה עדיין לא הסתיימה."
    entries = await db_all("SELECT user_id FROM giveaway_entries WHERE message_id=?", (message_id,))
    winners = random.sample([entry["user_id"] for entry in entries], min(row["winner_count"], len(entries)))
    changed = await db_execute("UPDATE giveaways SET status='ended',winners_json=? WHERE message_id=? AND status='active'", (json.dumps(winners), message_id))
    if changed != 1:
        return "ההגרלה כבר הסתיימה."
    channel = bot.get_channel(row["channel_id"])
    if isinstance(channel, discord.TextChannel):
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(embed=giveaway_embed(row["prize"], winners, ended=True), view=None)
        except discord.HTTPException:
            log.exception("Could not edit giveaway message %s", message_id)
        result = ", ".join(f"<@{winner}>" for winner in winners) if winners else "לא היו משתתפים"
        await channel.send(embed=hebrew_embed("תוצאות ההגרלה", f"הפרס: **{row['prize']}**\nהזוכים: {result}", discord.Color.gold()))
    return "ההגרלה הסתיימה."


def giveaway_embed(prize: str, winners: list[int], ended: bool = False, ends_at: Optional[float] = None, count: Optional[int] = None):
    if ended:
        text = f"הפרס: **{prize}**\n" + ("הזוכים: " + ", ".join(f"<@{winner}>" for winner in winners) if winners else "לא היו משתתפים.")
        return hebrew_embed("ההגרלה הסתיימה", text, discord.Color.gold())
    return hebrew_embed("🎉 הגרלה 🎉", f"**הפרס:** {prize}\n**מספר זוכים:** {count}\n**מסתיימת:** <t:{int(ends_at)}:R>\nלחצו על הכפתור כדי להשתתף!", discord.Color.gold())


giveaway_group = app_commands.Group(name="giveaway", description="יצירה וניהול של הגרלות", guild_only=True)


@giveaway_group.command(name="start", description="יצירת הגרלה חדשה")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(prize="הפרס בהגרלה", duration="משך כגון 30m, 4h או 2d", winners="מספר הזוכים")
async def giveaway_start(interaction: discord.Interaction, prize: app_commands.Range[str, 1, 150], duration: str, winners: app_commands.Range[int, 1, 20] = 1):
    seconds = parse_duration(duration)
    if seconds is None:
        return await send_ephemeral(interaction, "משך הזמן אינו תקין. השתמשו למשל ב־30m, 4h או 2d (מינימום 10 שניות).")
    ends_at = utcnow() + seconds
    await interaction.response.defer(ephemeral=True)
    message = await interaction.channel.send(embed=giveaway_embed(prize, [], ends_at=ends_at, count=winners), view=GiveawayView())
    await db_execute("INSERT INTO giveaways(message_id,guild_id,channel_id,host_id,prize,winner_count,ends_at,status) VALUES(?,?,?,?,?,?,?,'active')", (message.id, interaction.guild_id, interaction.channel_id, interaction.user.id, prize, winners, ends_at))
    await interaction.followup.send("ההגרלה פורסמה בהצלחה.", ephemeral=True)


async def get_giveaway_message_id(interaction: discord.Interaction, message_id: Optional[str]) -> Optional[int]:
    if message_id:
        try:
            return int(message_id)
        except ValueError:
            return None
    row = await db_one("SELECT message_id FROM giveaways WHERE guild_id=? AND status='active' ORDER BY ends_at DESC LIMIT 1", (interaction.guild_id,))
    return row["message_id"] if row else None


@giveaway_group.command(name="end", description="סיום הגרלה פעילה")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(message_id="מזהה הודעת ההגרלה; ברירת מחדל היא ההגרלה הפעילה האחרונה")
async def giveaway_end(interaction: discord.Interaction, message_id: Optional[str] = None):
    target = await get_giveaway_message_id(interaction, message_id)
    if not target:
        return await send_ephemeral(interaction, "לא נמצאה הגרלה פעילה.")
    result = await finish_giveaway(target, forced=True)
    await send_ephemeral(interaction, result)


@giveaway_group.command(name="cancel", description="ביטול הגרלה ללא בחירת זוכים")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(message_id="מזהה הודעת ההגרלה; ברירת מחדל היא ההגרלה הפעילה האחרונה")
async def giveaway_cancel(interaction: discord.Interaction, message_id: Optional[str] = None):
    target = await get_giveaway_message_id(interaction, message_id)
    row = await db_one("SELECT * FROM giveaways WHERE message_id=? AND status='active'", (target,)) if target else None
    if not row:
        return await send_ephemeral(interaction, "לא נמצאה הגרלה פעילה.")
    await db_execute("UPDATE giveaways SET status='cancelled' WHERE message_id=?", (target,))
    channel = bot.get_channel(row["channel_id"])
    if channel:
        try:
            msg = await channel.fetch_message(target)
            await msg.edit(embed=hebrew_embed("ההגרלה בוטלה", f"הפרס: {row['prize']}", discord.Color.red()), view=None)
        except discord.HTTPException:
            log.exception("Could not edit cancelled giveaway")
    await send_ephemeral(interaction, "ההגרלה בוטלה.")


@giveaway_group.command(name="reroll", description="בחירה מחדש של זוכים")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(message_id="מזהה הודעת ההגרלה; ברירת מחדל היא ההגרלה האחרונה שהסתיימה")
async def giveaway_reroll(interaction: discord.Interaction, message_id: Optional[str] = None):
    if message_id:
        try:
            target = int(message_id)
        except ValueError:
            target = 0
    else:
        row = await db_one("SELECT message_id FROM giveaways WHERE guild_id=? AND status='ended' ORDER BY ends_at DESC LIMIT 1", (interaction.guild_id,))
        target = row["message_id"] if row else 0
    row = await db_one("SELECT * FROM giveaways WHERE message_id=? AND status='ended'", (target,)) if target else None
    if not row:
        return await send_ephemeral(interaction, "לא נמצאה הגרלה שהסתיימה.")
    old_winners = set(json.loads(row["winners_json"]))
    entries = await db_all("SELECT user_id FROM giveaway_entries WHERE message_id=?", (target,))
    candidates = [entry["user_id"] for entry in entries if entry["user_id"] not in old_winners]
    winners = random.sample(candidates, min(row["winner_count"], len(candidates)))
    await db_execute("UPDATE giveaways SET winners_json=? WHERE message_id=?", (json.dumps(winners), target))
    await interaction.channel.send(embed=hebrew_embed("בחירה מחדש של זוכים", ", ".join(f"<@{user}>" for user in winners) if winners else "אין משתתפים נוספים.", discord.Color.gold()))
    await send_ephemeral(interaction, "בוצעה בחירה מחדש.")


bot.tree.add_command(giveaway_group)


# Fast drop
class DropView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="קבלת הפרס", style=discord.ButtonStyle.success, custom_id="guybot:drop:claim", emoji="⚡")
    async def win(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await db_one("SELECT * FROM drops WHERE message_id=?", (interaction.message.id,))
        if not row or row["status"] != "active":
            return await send_ephemeral(interaction, "הפרס כבר נלקח.")
        changed = await db_execute("UPDATE drops SET status='claimed',winner_id=? WHERE message_id=? AND status='active'", (interaction.user.id, interaction.message.id))
        if changed != 1:
            return await send_ephemeral(interaction, "מישהו כבר הקדים אתכם!")
        await interaction.response.edit_message(embed=hebrew_embed("הפרס נלקח!", f"{interaction.user.mention} זכו ב־**{row['prize']}** ⚡", discord.Color.green()), view=None)


fast_group = app_commands.Group(name="fast", description="ניהול דרופים מהירים", guild_only=True)


@fast_group.command(name="drop", description="יצירת דרופ שבו הראשון זוכה")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(prize="הפרס למשתמש הראשון שילחץ")
async def fast_drop(interaction: discord.Interaction, prize: app_commands.Range[str, 1, 150]):
    await interaction.response.defer(ephemeral=True)
    message = await interaction.channel.send(embed=hebrew_embed("⚡ דרופ מהיר!", f"הראשונים שילחצו על הכפתור יזכו ב־**{prize}**!", discord.Color.orange()), view=DropView())
    await db_execute("INSERT INTO drops(message_id,guild_id,prize,status) VALUES(?,?,?,'active')", (message.id, interaction.guild_id, prize))
    await interaction.followup.send("הדרופ פורסם!", ephemeral=True)


bot.tree.add_command(fast_group)


# Portfolio applications
class PortfolioReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def review(self, interaction: discord.Interaction, approve: bool):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await send_ephemeral(interaction, "הפעולה זמינה רק בתוך שרת.")
        app = await db_one("SELECT * FROM portfolio_apps WHERE review_message_id=?", (interaction.message.id,))
        role_id = await get_setting(interaction.guild_id, "portfolio_staff_role")
        if not app or app["status"] != "pending":
            return await send_ephemeral(interaction, "הבקשה כבר טופלה.")
        if not is_staff(interaction.user, int(role_id) if role_id else None):
            return await send_ephemeral(interaction, "רק צוות השרת יכול לטפל בבקשות.")
        if approve:
            member = interaction.guild.get_member(app["applicant_id"])
            username = member.display_name if member else f"member-{app['applicant_id']}"
            channel_name = re.sub(r"[^a-z0-9-]", "-", username.lower().replace(" ", "-"))[:90].strip("-") or f"portfolio-{app['applicant_id']}"
            category_id = await get_setting(interaction.guild_id, "portfolio_category")
            category = interaction.guild.get_channel(int(category_id)) if category_id else None
            overwrites = {interaction.guild.default_role: discord.PermissionOverwrite(view_channel=True, read_message_history=True)}
            if member:
                overwrites[member] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True)
            portfolio_channel = await interaction.guild.create_text_channel(channel_name, category=category if isinstance(category, discord.CategoryChannel) else None, overwrites=overwrites, topic=f"תיק העבודות של {username}")
            await portfolio_channel.send(embed=hebrew_embed(f"תיק העבודות של {username}", "הבקשה אושרה. בהצלחה!", discord.Color.green()))
            images = await db_all("SELECT filename,data FROM portfolio_images WHERE app_id=? ORDER BY position", (app["id"],))
            await portfolio_channel.send(files=[discord.File(io.BytesIO(image["data"]), filename=image["filename"]) for image in images])
            await db_execute("UPDATE portfolio_apps SET status='approved' WHERE id=?", (app["id"],))
            await interaction.response.edit_message(embed=hebrew_embed("בקשת תיק עבודות אושרה", f"הערוץ נוצר: {portfolio_channel.mention}", discord.Color.green()), view=None)
        else:
            await db_execute("UPDATE portfolio_apps SET status='rejected' WHERE id=?", (app["id"],))
            await interaction.response.edit_message(embed=hebrew_embed("בקשת תיק עבודות נדחתה", f"טופלה על ידי {interaction.user.mention}.", discord.Color.red()), view=None)

    @discord.ui.button(label="אישור", style=discord.ButtonStyle.success, custom_id="guybot:portfolio:approve", emoji="✅")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.review(interaction, True)

    @discord.ui.button(label="דחייה", style=discord.ButtonStyle.danger, custom_id="guybot:portfolio:reject", emoji="❌")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.review(interaction, False)


portfolio_group = app_commands.Group(name="portfolio", description="הגשת תיקי עבודות ובדיקתם", guild_only=True)


@portfolio_group.command(name="setup", description="הגדרת ערוצי הגשה, בדיקה ותיקים")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(panel_channel="ערוץ פאנל ההגשה", review_channel="ערוץ צוות לבדיקת בקשות", staff_role="תפקיד הצוות שמאשר בקשות", category="קטגוריה אופציונלית לתיקים שאושרו")
async def portfolio_setup(interaction: discord.Interaction, panel_channel: discord.TextChannel, review_channel: discord.TextChannel, staff_role: discord.Role, category: Optional[discord.CategoryChannel] = None):
    for key, value in (("portfolio_panel_channel", panel_channel.id), ("portfolio_review_channel", review_channel.id), ("portfolio_staff_role", staff_role.id), ("portfolio_category", category.id if category else None)):
        await set_setting(interaction.guild_id, key, str(value) if value is not None else None)
    await review_channel.set_permissions(interaction.guild.default_role, view_channel=False)
    await review_channel.set_permissions(staff_role, view_channel=True, send_messages=True, read_message_history=True)
    if interaction.guild.me:
        await review_channel.set_permissions(interaction.guild.me, view_channel=True, send_messages=True, read_message_history=True, embed_links=True)
    await send_ephemeral(interaction, "מערכת תיקי העבודות הוגדרה.")


@portfolio_group.command(name="panel", description="פרסום פאנל הגשת תיק עבודות")
@app_commands.checks.has_permissions(manage_guild=True)
async def portfolio_panel(interaction: discord.Interaction):
    channel_id = await get_setting(interaction.guild_id, "portfolio_panel_channel")
    channel = interaction.guild.get_channel(int(channel_id)) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return await send_ephemeral(interaction, "יש להגדיר תחילה את המערכת באמצעות /portfolio setup.")
    await channel.send(embed=hebrew_embed("הגשת תיק עבודות", "כדי להגיש בקשה, השתמשו בפקודה /portfolio apply וצרפו בדיוק שלוש תמונות."))
    await send_ephemeral(interaction, "פאנל תיק העבודות פורסם.")


@portfolio_group.command(name="apply", description="הגשת תיק עבודות עם שלוש תמונות")
@app_commands.describe(image1="תמונה ראשונה", image2="תמונה שנייה", image3="תמונה שלישית")
async def portfolio_apply(interaction: discord.Interaction, image1: discord.Attachment, image2: discord.Attachment, image3: discord.Attachment):
    if not interaction.guild:
        return await send_ephemeral(interaction, "ניתן להגיש בקשה רק בתוך שרת.")
    review_id = await get_setting(interaction.guild_id, "portfolio_review_channel")
    review_channel = interaction.guild.get_channel(int(review_id)) if review_id else None
    if not isinstance(review_channel, discord.TextChannel):
        return await send_ephemeral(interaction, "מערכת תיק העבודות עדיין לא הוגדרה.")
    images = [image1, image2, image3]
    if any((attachment.content_type or "").split(";")[0].lower() not in {"image/png", "image/jpeg", "image/gif", "image/webp"} for attachment in images):
        return await send_ephemeral(interaction, "יש לצרף בדיוק שלוש תמונות בפורמט PNG, JPEG, GIF או WEBP.")
    if any(attachment.size > 8 * 1024 * 1024 for attachment in images):
        return await send_ephemeral(interaction, "גודל כל תמונה חייב להיות עד 8MB.")
    pending = await db_one("SELECT id FROM portfolio_apps WHERE guild_id=? AND applicant_id=? AND status='pending'", (interaction.guild_id, interaction.user.id))
    if pending:
        return await send_ephemeral(interaction, "כבר קיימת לכם בקשה שממתינה לבדיקה.")
    await interaction.response.defer(ephemeral=True)
    image_data = [await attachment.read() for attachment in images]
    extension_by_type = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
    filenames = [f"image-{index}.{extension_by_type[(attachment.content_type or '').split(';')[0].lower()]}" for index, attachment in enumerate(images, start=1)]
    cursor_connection = await aiosqlite.connect(DATABASE_PATH)
    try:
        cursor = await cursor_connection.execute("INSERT INTO portfolio_apps(guild_id,applicant_id,images_json,status,created_at) VALUES(?,?,?,'pending',?)", (interaction.guild_id, interaction.user.id, json.dumps(filenames), utcnow()))
        await cursor_connection.commit()
        app_id = cursor.lastrowid
        await cursor_connection.executemany("INSERT INTO portfolio_images(app_id,position,filename,data) VALUES(?,?,?,?)", [(app_id, index, filename, data) for index, (filename, data) in enumerate(zip(filenames, image_data), start=1)])
        await cursor_connection.commit()
    finally:
        await cursor_connection.close()
    embed = hebrew_embed("בקשת תיק עבודות חדשה", f"משתמש: {interaction.user.mention}\nמזהה בקשה: `{app_id}`\nמצורפות שלוש תמונות לבדיקה.", discord.Color.blurple())
    embed.set_image(url=f"attachment://{filenames[0]}")
    embed.add_field(name="תמונות נוספות", value=f"{filenames[1]} • {filenames[2]}")
    review_files = [discord.File(io.BytesIO(data), filename=filename) for filename, data in zip(filenames, image_data)]
    review_message = await review_channel.send(embed=embed, files=review_files, view=PortfolioReviewView())
    await db_execute("UPDATE portfolio_apps SET review_message_id=? WHERE id=?", (review_message.id, app_id))
    await interaction.followup.send("הבקשה נשלחה לצוות לבדיקה.", ephemeral=True)


bot.tree.add_command(portfolio_group)


# Feedback
class FeedbackModal(discord.ui.Modal):
    def __init__(self, rating: int):
        super().__init__(title="שליחת משוב")
        self.rating = rating
        self.comment = discord.ui.TextInput(label="המשוב שלכם", placeholder="כתבו כמה מילים על החוויה שלכם", required=True, max_length=1000, style=discord.TextStyle.paragraph)
        self.add_item(self.comment)

    async def on_submit(self, interaction: discord.Interaction):
        channel_id = await get_setting(interaction.guild_id, "feedback_channel")
        channel = interaction.guild.get_channel(int(channel_id)) if interaction.guild and channel_id else None
        if not isinstance(channel, discord.TextChannel):
            return await send_ephemeral(interaction, "ערוץ המשוב אינו מוגדר. פנו לצוות השרת.")
        await db_execute("INSERT INTO feedback(guild_id,user_id,rating,comment,created_at) VALUES(?,?,?,?,?)", (interaction.guild_id, interaction.user.id, self.rating, str(self.comment.value), utcnow()))
        embed = hebrew_embed("משוב חדש", f"**משתמש:** {interaction.user.mention}\n**דירוג:** {'⭐' * self.rating}\n**הודעה:** {discord.utils.escape_mentions(self.comment.value)}", discord.Color.gold())
        await channel.send(embed=embed)
        await send_ephemeral(interaction, "תודה רבה על המשוב! 💛")


class FeedbackPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for rating in range(1, 6):
            self.add_item(FeedbackRatingButton(rating))


class FeedbackRatingButton(discord.ui.Button):
    def __init__(self, rating: int):
        super().__init__(label=f"{rating} כוכבים", style=discord.ButtonStyle.secondary, custom_id=f"guybot:feedback:{rating}", emoji="⭐")
        self.rating = rating

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(FeedbackModal(self.rating))


feedback_group = app_commands.Group(name="feedback", description="הגדרת פאנל משוב", guild_only=True)


@feedback_group.command(name="setup", description="הגדרת ערוץ קבלת המשוב")
@app_commands.checks.has_permissions(manage_guild=True)
async def feedback_setup(interaction: discord.Interaction, channel: discord.TextChannel):
    await set_setting(interaction.guild_id, "feedback_channel", str(channel.id))
    await set_setting(interaction.guild_id, "feedback_panel_channel", str(channel.id))
    await send_ephemeral(interaction, "ערוץ המשוב הוגדר.")


@feedback_group.command(name="panel", description="פרסום פאנל דירוג ומשוב")
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(channel="ערוץ לפרסום הפאנל (אופציונלי)")
async def feedback_panel(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
    target = channel
    if not target:
        channel_id = await get_setting(interaction.guild_id, "feedback_panel_channel")
        target = interaction.guild.get_channel(int(channel_id)) if channel_id else None
    if not isinstance(target, discord.TextChannel):
        return await send_ephemeral(interaction, "יש להגדיר ערוץ משוב באמצעות /feedback setup.")
    await target.send(embed=hebrew_embed("נשמח לשמוע מכם", "בחרו דירוג של 1 עד 5 כוכבים וכתבו לנו משוב."), view=FeedbackPanelView())
    await send_ephemeral(interaction, "פאנל המשוב פורסם.")


bot.tree.add_command(feedback_group)


# Admin message sending
message_group = app_commands.Group(name="message", description="שליחת הודעה לערוץ", guild_only=True)


@message_group.command(name="send", description="שליחת הודעה או הטמעה לערוץ")
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(channel="ערוץ היעד", content="הודעה רגילה (אופציונלי)", title="כותרת להטמעה", description="תיאור להטמעה", color="צבע HEX כגון #5865F2", footer="כותרת תחתונה")
async def message_send(interaction: discord.Interaction, channel: discord.TextChannel, content: Optional[str] = None, title: Optional[str] = None, description: Optional[str] = None, color: Optional[str] = None, footer: Optional[str] = None):
    if not content and not title and not description:
        return await send_ephemeral(interaction, "יש לספק הודעה או כותרת/תיאור להטמעה.")
    embed = None
    if title or description:
        try:
            color_value = int((color or "#5865F2").lstrip("#"), 16)
            if len((color or "#5865F2").lstrip("#")) not in (6,):
                raise ValueError
            embed = discord.Embed(title=title, description=description, color=discord.Color(color_value))
        except ValueError:
            return await send_ephemeral(interaction, "צבע לא תקין. השתמשו בקוד HEX בן שש ספרות, לדוגמה #5865F2.")
        if footer:
            embed.set_footer(text=footer[:2048])
    try:
        await channel.send(content=content[:2000] if content else None, embed=embed)
    except discord.Forbidden:
        return await send_ephemeral(interaction, "אין לבוט הרשאה לשלוח הודעות בערוץ שנבחר.")
    await send_ephemeral(interaction, "ההודעה נשלחה.")


bot.tree.add_command(message_group)


# Background removal
background_group = app_commands.Group(name="background", description="הגדרת הסרת רקע מתמונות", guild_only=True)


@background_group.command(name="setup", description="בחירת ערוץ להסרת רקע")
@app_commands.checks.has_permissions(manage_guild=True)
async def background_setup(interaction: discord.Interaction, channel: discord.TextChannel):
    await set_setting(interaction.guild_id, "background_channel", str(channel.id))
    await send_ephemeral(interaction, "ערוץ הסרת הרקע הוגדר. תמונות חדשות בערוץ יעובדו אוטומטית.")


bot.tree.add_command(background_group)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    channel_id = await get_setting(message.guild.id, "background_channel")
    if not channel_id or str(message.channel.id) != channel_id:
        return
    attachments = [attachment for attachment in message.attachments if (attachment.content_type or "").startswith("image/")]
    if not attachments:
        return
    attachment = attachments[0]
    if attachment.size > 15 * 1024 * 1024:
        await message.reply("התמונה גדולה מדי לעיבוד. הגודל המרבי הוא 15MB.", mention_author=False)
        return
    status = await message.reply("מסירים את הרקע מהתמונה…", mention_author=False)
    try:
        image_bytes = await attachment.read()
        def process_image(data: bytes) -> bytes:
            from rembg import remove
            from PIL import Image
            result = remove(data)
            image = Image.open(io.BytesIO(result)).convert("RGBA")
            output = io.BytesIO()
            image.save(output, format="PNG", optimize=True)
            return output.getvalue()
        png = await asyncio.to_thread(process_image, image_bytes)
        await status.edit(content="הנה התמונה עם רקע שקוף:")
        await message.channel.send(file=discord.File(io.BytesIO(png), filename="background-removed.png"), reference=message, mention_author=False)
    except Exception:
        log.exception("Background removal failed in guild %s", message.guild.id)
        await status.edit(content="לא הצלחנו לעבד את התמונה. נסו קובץ תמונה אחר או פנו למנהל השרת.")


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        text = "אין לכם הרשאה להשתמש בפקודה הזאת."
    elif isinstance(error, app_commands.CommandOnCooldown):
        text = "הפקודה זמינה שוב בעוד זמן קצר."
    else:
        log.error("Slash command failed", exc_info=(type(error), error, error.__traceback__))
        text = "אירעה שגיאה בעת ביצוע הפקודה. בדקו את הגדרות הבוט או פנו למנהל השרת."
    try:
        await send_ephemeral(interaction, text)
    except discord.HTTPException:
        log.exception("Could not report slash command error")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN is missing. Copy .env.example to .env and set your bot token.")
    bot.run(TOKEN, log_handler=None)
