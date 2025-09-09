# cogs/shop.py
import os
import asyncio
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands
from typing import Optional
from sheets.manager import SheetManager
from utils.db import DB
from utils.validation import normalize_character_name, parse_price_to_cp

SHEET_NAME = os.getenv("GOOGLE_SHEET_NAME", "Stonewall_Commisary")
SHOPKEEPER_ROLE_ID = int(os.getenv("SHOPKEEPER_ROLE_ID", "0"))
ORDERS_CHANNEL_ID_ENV = int(os.getenv("ORDERS_CHANNEL_ID", "0"))

# UI limits / constants
MAX_OPTIONS = 25  # Discord max options per select
EMOJI_CART = "\U0001F6D2"  # ??
EMOJI_CANCEL = "\U0001F6D1"  # ??
EMOJI_CHECK = "\u2705"  # ?

def is_shopkeeper():
    async def predicate(interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member):
            return False
        return any(r.id == SHOPKEEPER_ROLE_ID for r in interaction.user.roles)
    return app_commands.check(predicate)

class TicketActions(discord.ui.View):
    def __init__(self, cog: "ShopCog"):
        super().__init__(timeout=None)
        self.cog = cog
    async def _ensure_shopkeeper(self, i: discord.Interaction) -> bool:
        if not isinstance(i.user, discord.Member):
            return False
        return any(r.id == SHOPKEEPER_ROLE_ID for r in i.user.roles)
    @discord.ui.button(style=discord.ButtonStyle.success, label="Fulfill", custom_id="order_fulfill")
    async def fulfill(self, i: discord.Interaction, button: discord.ui.Button):
        await i.response.defer(ephemeral=True)
        if not await self._ensure_shopkeeper(i):
            return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
        order = await self.cog.db.get_order_by_message(i.message.id)
        if not order:
            return await i.followup.send("Order not found.", ephemeral=True)
        order_id = int(order["order_id"])
        lines = await self.cog.db.get_lines(order_id)
        await self.cog.sheet.log_lines_to_requests(
            lines=lines,
            discord_id=int(order["user_id"]),
            discord_name=str(i.guild.get_member(int(order["user_id"])) or order["user_id"]),
            ticket_id=i.message.id,
            status="Fulfilled",
            assigned_to=str(i.user),
            decrement_stock=True,
        )
        await self.cog.db.close_order(order_id, "fulfilled")

        # Edit the ticket embed and remove buttons so it can't be double-processed
        try:
            emb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(emb, f"{EMOJI_CHECK} Fulfilled by {i.user} at {ts}")
            await i.message.edit(embed=emb, view=None)
        except Exception:
            pass

        # Update shopper receipt thread, if present
        try:
            thr = await self.cog.db.get_order_thread(order_id)
            thread_id = int(thr.get("thread_channel_id") or 0)
            msg_id = int(thr.get("thread_message_id") or 0)
            if thread_id and msg_id and i.guild:
                tchan = i.guild.get_channel(thread_id)
                if tchan is None:
                    try:
                        tchan = await i.guild.fetch_channel(thread_id)
                    except Exception:
                        tchan = None
                if isinstance(tchan, discord.Thread):
                    try:
                        if getattr(tchan, "archived", False):
                            await tchan.edit(archived=False, locked=False)
                    except Exception:
                        pass
                    try:
                        tmsg = await tchan.fetch_message(msg_id)
                        temb = tmsg.embeds[0] if tmsg.embeds else discord.Embed(title="Order Receipt")
                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                        temb.add_field(name="Status", value=f"{EMOJI_CHECK} Fulfilled by {i.user} at {ts}", inline=False)
                        await tmsg.edit(embed=temb, view=None)
                    except Exception:
                        pass

                    # Tag the order owner about fulfillment
                    try:
                        owner_id = int(order.get("user_id") or 0)
                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                        await tchan.send(f"\u2705 <@{owner_id}>, your order has been fulfilled by {i.user} at {ts}.")
                    except Exception:
                        pass
        except Exception:
            pass

        # Final confirmation to the shopkeeper
        await i.followup.send(f"\u2705 Fulfilled. Logged to Sheets and stock updated.", ephemeral=True)
        return
        await i.followup.send(f"{EMOJI_CHECK} Fulfilled. Logged to Sheets and stock updated.", ephemeral=True)
    @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel", custom_id="order_cancel")
    async def cancel(self, i: discord.Interaction, button: discord.ui.Button):
        await i.response.defer(ephemeral=True)
        if not await self._ensure_shopkeeper(i):
            return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
        order = await self.cog.db.get_order_by_message(i.message.id)
        if not order:
            return await i.followup.send("Order not found.", ephemeral=True)
        order_id = int(order["order_id"])

        # No logging to Sheets for cancelled tickets
        await self.cog.db.close_order(order_id, "cancelled")

        # Edit the ticket embed and remove buttons so it can't be double-processed
        try:
            emb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(emb, f"{EMOJI_CANCEL} Cancelled by {i.user} at {ts}")
            await i.message.edit(embed=emb, view=None)
        except Exception:
            pass

        # Update shopper receipt thread, if present
        try:
            thr = await self.cog.db.get_order_thread(order_id)
            thread_id = int(thr.get("thread_channel_id") or 0)
            msg_id = int(thr.get("thread_message_id") or 0)
            if thread_id and msg_id and i.guild:
                tchan = i.guild.get_channel(thread_id)
                if tchan is None:
                    try:
                        tchan = await i.guild.fetch_channel(thread_id)
                    except Exception:
                        tchan = None
                if isinstance(tchan, discord.Thread):
                    try:
                        if getattr(tchan, "archived", False):
                            await tchan.edit(archived=False, locked=False)
                    except Exception:
                        pass
                    try:
                        tmsg = await tchan.fetch_message(msg_id)
                        temb = tmsg.embeds[0] if tmsg.embeds else discord.Embed(title="Order Receipt")
                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                        self.cog._set_status_field(temb, f"{EMOJI_CANCEL} Cancelled by {i.user} at {ts}")
                        await tmsg.edit(embed=temb, view=None)
                    except Exception:
                        pass
        except Exception:
            pass
        await i.followup.send(f"Order Cancelled.", ephemeral=True)

class UserOrderActions(discord.ui.View):
    def __init__(self, cog: "ShopCog", order_id: int, owner_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.order_id = order_id
        self.owner_id = owner_id
    @discord.ui.button(style=discord.ButtonStyle.secondary, label="Edit Order", custom_id="user_edit")
    async def user_edit(self, i: discord.Interaction, button: discord.ui.Button):
        await i.response.defer(ephemeral=True)
        # Only order owner may edit
        if int(i.user.id) != int(self.owner_id):
            return await i.followup.send("Only the order owner can edit.", ephemeral=True)
        order = await self.cog.db.get_order_by_id(self.order_id)
        if not order or str(order.get("status")) != "open":
            return await i.followup.send("This order is no longer open.", ephemeral=True)
        # Time-gate editing (15 minutes)
        try:
            created_at = int(order.get("created_at") or 0)
        except Exception:
            created_at = 0
        now_ts = int(datetime.now(timezone.utc).timestamp())
        if created_at and now_ts - created_at > 15 * 60:
            return await i.followup.send("Editing window has expired.", ephemeral=True)

        # Move order lines back into cart and cancel order
        lines = await self.cog.db.get_lines(self.order_id)
        for ln in lines:
            try:
                await self.cog.db.add_to_cart(
                    i.user.id,
                    str(ln.get("item_id")),
                    str(ln.get("name")),
                    int(ln.get("qty") or 0),
                    int(ln.get("price_cp") or 0),
                    ln.get("purpose") or "",
                )
            except Exception:
                pass
        # Optionally log cancellation to Sheets
        try:
            await self.cog.sheet.log_lines_to_requests(
                lines=lines,
                discord_id=int(self.owner_id),
                discord_name=str(i.user),
                ticket_id=int(order.get("message_id") or 0),
                status="Cancelled",
                assigned_to=str(i.user),
                decrement_stock=False,
            )
        except Exception:
            pass
        await self.cog.db.close_order(self.order_id, "cancelled")

        # Update the orders channel ticket
        try:
            ocid = await self.cog.get_orders_channel_id()
            ch = i.guild.get_channel(ocid) if i.guild else None
            if ch and int(order.get("message_id") or 0):
                msg = await ch.fetch_message(int(order["message_id"]))
                emb = msg.embeds[0] if msg.embeds else discord.Embed(title="Order")
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                self.cog._set_status_field(emb, f"{EMOJI_CANCEL} Cancelled by {i.user} (edit) at {ts}")
                await msg.edit(embed=emb, view=None)
        except Exception:
            pass

        # Update this receipt thread message
        try:
            temb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order Receipt")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(temb, f"{EMOJI_CANCEL} Cancelled by {i.user} (edit) at {ts}")
            await i.message.edit(embed=temb, view=None)
        except Exception:
            pass

        await i.followup.send("Order moved back to cart for editing.", ephemeral=True)
        try:
            embed2, view2 = await self.cog._render_manage_cart(i.user)
            await self.cog._edit_panel(i, embed2, view2)
        except Exception:
            pass
    @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel Order", custom_id="user_cancel")
    async def user_cancel(self, i: discord.Interaction, button: discord.ui.Button):
        await i.response.defer(ephemeral=True)
        if int(i.user.id) != int(self.owner_id):
            return await i.followup.send("Only the order owner can cancel here.", ephemeral=True)
        order = await self.cog.db.get_order_by_id(self.order_id)
        if not order or str(order.get("status")) != "open":
            return await i.followup.send("This order is no longer open.", ephemeral=True)
        lines = await self.cog.db.get_lines(self.order_id)
        try:
            await self.cog.sheet.log_lines_to_requests(
                lines=lines,
                discord_id=int(self.owner_id),
                discord_name=str(i.user),
                ticket_id=int(order.get("message_id") or 0),
                status="Cancelled",
                assigned_to=str(i.user),
                decrement_stock=False,
            )
        except Exception:
            pass
        await self.cog.db.close_order(self.order_id, "cancelled")

        # Update orders channel ticket
        try:
            ocid = await self.cog.get_orders_channel_id()
            ch = i.guild.get_channel(ocid) if i.guild else None
            if ch and int(order.get("message_id") or 0):
                msg = await ch.fetch_message(int(order["message_id"]))
                emb = msg.embeds[0] if msg.embeds else discord.Embed(title="Order")
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                self.cog._set_status_field(emb, f"{EMOJI_CANCEL} Cancelled by {i.user} at {ts}")
                await msg.edit(embed=emb, view=None)
        except Exception:
            pass

        # Update this thread receipt
        try:
            temb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order Receipt")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(temb, f"{EMOJI_CANCEL} Cancelled by {i.user} at {ts}")
            await i.message.edit(embed=temb, view=None)
        except Exception:
            pass

        # Clean, explicit emoji to avoid mojibake
        await i.followup.send("Order cancelled.", ephemeral=True)
        return

class ShopCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        creds = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.sheet = SheetManager(SHEET_NAME, credentials_file=creds)
        self.db = DB(path=os.getenv("DB_PATH", "data/commisary.db"))
        self.panels: dict[int, int] = {}  # user_id -> ephemeral panel message_id
        self.debug_mode: bool = str(os.getenv("DEBUG_MODE", "false")).lower() in ("1", "true", "yes", "on")
        self._home_view: Optional["ShopHomeView"] = None
        # Background weekly scheduler
        self._weekly_task: Optional[asyncio.Task] = None
        try:
            self._weekly_task = self.bot.loop.create_task(self._weekly_scheduler())
        except Exception:
            self._weekly_task = None

    async def _weekly_scheduler(self):
        await self.bot.wait_until_ready()
        from datetime import timedelta as _td
        while not self.bot.is_closed():
            try:
                weekday_str = await self.db.get_setting("weekly_reset_weekday")  # 0=Mon..6=Sun
                time_str = await self.db.get_setting("weekly_reset_time")  # HH:MM UTC
                if not weekday_str or not time_str:
                    await asyncio.sleep(300)
                    continue
                try:
                    target_wd = int(weekday_str)
                except Exception:
                    target_wd = 0
                try:
                    hh, mm = [int(x) for x in time_str.split(":", 1)]
                except Exception:
                    hh, mm = 2, 0
                now = datetime.now(timezone.utc)
                base = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                days_ahead = (target_wd - base.weekday()) % 7
                if days_ahead == 0 and base <= now:
                    days_ahead = 7
                run_at = base + _td(days=days_ahead)
                wait_s = max(5.0, (run_at - now).total_seconds())
                await asyncio.sleep(wait_s)
                await self._do_weekly_maintenance()
            except Exception:
                await asyncio.sleep(300)

    async def _do_weekly_maintenance(self):
        # 1) Sync Storefront to local DB
        try:
            rows = await asyncio.to_thread(self.sheet.get_storefront)
            items = []
            for r in rows:
                name = r.get("name")
                if not name:
                    continue
                items.append(
                    {
                        "item_id": r.get("item_id") or name,
                        "name": name,
                        "price_cp": int(r.get("price_cp") or 0),
                        "weekly_max": int(r.get("weekly_max") or 0),
                        "note": r.get("note", ""),
                        "category": r.get("category", ""),
                        "for_sale": 1,
                    }
                )
            if items:
                await self.db.upsert_items(items)
        except Exception:
            pass
        # 2) Reset weekly counters timestamp
        try:
            now_ts = int(datetime.now(timezone.utc).timestamp())
            await self.db.set_last_weekly_reset_ts(now_ts)
        except Exception:
            pass
        # 3) Optional log
        try:
            log_channel_id = await self.db.get_setting_int("admin_log_channel_id")
            if log_channel_id:
                ch = self.bot.get_channel(log_channel_id)
                if isinstance(ch, discord.TextChannel):
                    await ch.send("Weekly maintenance: synced storefront and reset weekly counters.")
        except Exception:
            pass

    # ---------- helpers ----------
    def _format_line_items(self, lines: list[dict], include_ids: bool = False) -> str:
        """Format cart/order lines into a bullet list.
        - include_ids: prefix each with [id] when available.
        """
        out: list[str] = []
        for ln in lines:
            name = ln.get("name")
            qty = int(ln.get("qty") or 0)
            price = int(ln.get("price_cp") or 0)
            left = f"{name} x{qty} \u2014 {self.sheet.format_cp(price)} each"
            if include_ids:
                left = f"[{ln.get('id')}] " + left
            out.append(f"\u2022 {left}")
        return "\n".join(out) if out else "*(empty)*"
    def _set_status_field(self, embed: discord.Embed, text: str) -> None:
        """Add or replace a single Status field with given text."""
        others = [(f.name, f.value, f.inline) for f in (embed.fields or []) if f.name != "Status"]
        embed.clear_fields()
        for n, v, inline in others:
            embed.add_field(name=n, value=v, inline=inline)
        embed.add_field(name="Status", value=text, inline=False)

    # ---------- first-run sync ----------
    async def initial_sync(self):
        """If DB has no items yet, pull Storefront from Sheets once."""
        try:
            current = await self.db.get_storefront()
            if current:
                print(f"[shop] DB has {len(current)} item(s); skipping first-run sync.")
                return
            print("[shop] First-run: syncing prices from Sheets...")
            rows = await asyncio.to_thread(self.sheet.get_storefront)
            items = []
            for r in rows:
                items.append(
                    {
                        "item_id": r.get("item_id")
                        or (r.get("name", "").lower().replace(" ", "-") or "item"),
                        "name": r["name"],
                        "price_cp": int(r.get("price_cp") or 0),
                        "weekly_max": int(r.get("weekly_max") or 0),
                        "note": r.get("note", ""),
                        "category": r.get("category", ""),
                        "for_sale": 1,
                    }
                )
            n = await self.db.upsert_items(items)
            print(f"[shop] First-run sync complete: {n} item(s).")
        except Exception as e:
            print(f"[shop] First-run sync FAILED: {e}")

    # ---------- settings helpers ----------
    async def get_orders_channel_id(self) -> int:
        cid = await self.db.get_orders_channel_id()
        if cid:
            return cid
        return int(ORDERS_CHANNEL_ID_ENV or 0)
    async def get_shop_channel_id(self) -> int:
        return await self.db.get_shop_channel_id()

    # ---------- shop home (static pinned message) ----------
    async def ensure_shop_home(self, guild: discord.Guild | None = None) -> None:
        try:
            shop_channel_id = await self.get_shop_channel_id()
            if not shop_channel_id:
                return
            if guild is None and self.bot.guilds:
                guild = self.bot.guilds[0]
            channel = None
            if guild:
                channel = guild.get_channel(shop_channel_id)
            if not isinstance(channel, discord.TextChannel):
                return

            # Ensure message exists
            msg_id = await self.db.get_shop_message_id()
            msg: discord.Message | None = None
            if msg_id:
                try:
                    msg = await channel.fetch_message(msg_id)
                except Exception:
                    msg = None

            # Build embed content
            emb = discord.Embed(
                title="Welcome to the Stonewall Commisary",
                description=(
                    "Press the button below to open your personal shop panel.\n"
                ),
                color=discord.Color.blurple(),
            )
            view = self._home_view or ShopHomeView(self)
            if msg is None:
                msg = await channel.send(embed=emb, view=view)
                await self.db.set_shop_message_id(int(msg.id))

                # Try to pin it
                try:
                    await msg.pin(reason="Commisary shop window")
                except Exception:
                    pass
            else:
                try:
                    await msg.edit(embed=emb, view=view)
                except Exception:
                    pass

                # Try to pin if not pinned
                try:
                    pins = await channel.pins()
                    if all(p.id != msg.id for p in pins):
                        await msg.pin(reason="Commisary shop window")
                except Exception:
                    pass
        except Exception:
            pass

    # ---------- panel utilities ----------
    async def _ensure_panel(self, interaction: discord.Interaction) -> int:
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            return msg_id
        msg = await interaction.followup.send("Loading shop...", ephemeral=True)

        # Normalize loading text to ASCII to avoid encoding issues
        await interaction.followup.edit_message(message_id=msg.id, content="Loading shop...", view=None)
        self.panels[interaction.user.id] = msg.id
        return msg.id
    async def _edit_panel(
        self, interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View
    ):

        # Sanitize embed text to avoid mojibake before sending
        embed = embed
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            try:
                await interaction.followup.edit_message(
                    message_id=msg_id, content=None, embed=embed, view=view
                )
                return
            except Exception:

                # If the tracked message no longer exists or cannot be edited,

                # drop the cache and post a fresh ephemeral panel.
                try:
                    self.panels.pop(interaction.user.id, None)
                except Exception:
                    pass
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        self.panels[interaction.user.id] = msg.id
    async def _post_receipt(self, interaction: discord.Interaction, order_id: int, embed_desc: str):
        try:
            receipt_thread_id = await self.db.get_receipt_thread_id(interaction.user.id)
            receipt_thread = None
            if receipt_thread_id and interaction.guild:
                maybe = interaction.guild.get_channel(receipt_thread_id)
                if maybe is None:
                    try:
                        maybe = await interaction.guild.fetch_channel(receipt_thread_id)
                    except Exception:
                        maybe = None
                if isinstance(maybe, discord.Thread):
                    receipt_thread = maybe
                    # If archived, try to reopen to post
                    try:
                        if getattr(receipt_thread, "archived", False):
                            await receipt_thread.edit(archived=False, locked=False)
                    except Exception:
                        pass

            # Create a private thread in the configured shop channel (preferred) or current channel
            if receipt_thread is None and interaction.guild:
                target_channel: discord.TextChannel | None = None
                try:
                    shop_cid = await self.get_shop_channel_id()
                    if shop_cid:
                        maybe_ch = interaction.guild.get_channel(shop_cid)
                        if isinstance(maybe_ch, discord.TextChannel):
                            target_channel = maybe_ch
                except Exception:
                    target_channel = None
                if target_channel is None and isinstance(interaction.channel, discord.TextChannel):
                    target_channel = interaction.channel
                if isinstance(target_channel, discord.TextChannel):
                    thread_name = f"receipts-{interaction.user.name}-{interaction.user.id}"
                    try:
                        receipt_thread = await target_channel.create_thread(
                            name=thread_name, type=discord.ChannelType.private_thread, invitable=False
                        )
                    except Exception:
                        receipt_thread = None
                if isinstance(receipt_thread, discord.Thread):
                    try:
                        await receipt_thread.add_user(interaction.user)
                    except Exception:
                        pass
                    try:
                        await self.db.set_receipt_thread_id(interaction.user.id, int(receipt_thread.id))
                    except Exception:
                        pass
            if receipt_thread and order_id:
                rec_embed = discord.Embed(title=f"Order \u2014 {interaction.user}", description=embed_desc, color=discord.Color.orange())
                rec_embed.add_field(name="Status", value="Open", inline=False)

                # Normalize title and sanitize to avoid mojibake
                rec_embed.title = f"Order \u2014 {interaction.user}"
                rec_embed = rec_embed
                try:
                    rec_msg = await receipt_thread.send(
                        embed=rec_embed,
                        view=UserOrderActions(self, int(order_id), int(interaction.user.id)),
                    )
                    await self.db.set_order_thread(int(order_id), int(receipt_thread.id), int(rec_msg.id))
                except Exception:
                    pass
        except Exception:
            pass
    async def _render_panel(self, user: discord.abc.User) -> tuple[discord.Embed, discord.ui.View]:
        items = await self.db.get_storefront()
        active_char = await self.db.get_active_character(user.id)
        chars = await self.db.list_characters(user.id)
        cart_info = await self.db.get_cart(user.id)
        lines = cart_info.get("lines", [])
        embed = discord.Embed(
            title="Stonewall Commisary",
            description="Select an item to add to your cart.",
            color=discord.Color.blurple(),
        )
        if lines:
            cart_desc = self._format_line_items(lines)
            total = sum(int(ln["qty"]) * int(ln["price_cp"]) for ln in lines)
            cart_desc += f"\n\n**Total:** {self.sheet.format_cp(total)}"
        else:
            cart_desc = "*(empty)*"
        if active_char:
            cart_desc += f"\n\nSending to Character: {active_char}"
        embed.add_field(name="Your Cart", value=cart_desc, inline=False)
        view = discord.ui.View(timeout=300)

        # Character selector (if any stored)
        if chars:
            char_options = [
                discord.SelectOption(label=name[:100], value=name)
                for name in chars[:MAX_OPTIONS]
            ]
            ph = active_char or "Choose Character"
            char_select = discord.ui.Select(placeholder=ph, options=char_options, row=0)
            async def on_pick_char(i: discord.Interaction):
                # Set the active character and refresh the panel so the label updates
                await i.response.defer(ephemeral=True)
                await self.db.set_active_character(i.user.id, char_select.values[0])
                try:
                    embed2, view2 = await self._render_panel(i.user)
                    await self._edit_panel(i, embed2, view2)
                except Exception:
                    pass
            char_select.callback = on_pick_char
            view.add_item(char_select)
        if items:
            options = []
            for it in items[:MAX_OPTIONS]:
                options.append(
                    discord.SelectOption(
                        label=it["name"][:100],
                        value=it["item_id"],
                        description=f"{self.sheet.format_cp(int(it['price_cp']))} | Weekly max {int(it.get('weekly_max',0))}"[:100],
                    )
                )
            select = discord.ui.Select(placeholder="Choose an item", options=options, row=1)
            async def on_pick(i: discord.Interaction):
                item_id = select.values[0]

                # Require an active character before adding anything
                current_active = await self.db.get_active_character(i.user.id)
                if not current_active:
                    return await i.response.send_message(
                        "Please set up a character first (Manage Characters).",
                        ephemeral=True,
                    )
                item = next((x for x in items if x["item_id"] == item_id), None)
                if not item:
                    return await i.response.send_message("Item not found.", ephemeral=True)
                class QuantityModal(discord.ui.Modal, title="Enter Quantity"):
                    def __init__(self, cog: "ShopCog", item: dict):
                        super().__init__(timeout=300)
                        self.cog = cog
                        self.item = item
                        self.qty = discord.ui.TextInput(
                            label="Quantity", placeholder="e.g., 1", required=True, min_length=1, max_length=4
                        )
                        self.add_item(self.qty)
                    async def on_submit(self, mi: discord.Interaction):
                        await mi.response.defer(ephemeral=True)
                        try:
                            qty = int(float(self.qty.value))
                            if qty <= 0:
                                await mi.followup.send(
                                    "Quantity must be a positive number.", ephemeral=True
                                )
                                embed2, view2 = await self.cog._render_panel(mi.user)
                                await self.cog._edit_panel(mi, embed2, view2)
                                return
                        except Exception:
                            await mi.followup.send(
                                "Quantity must be a number.", ephemeral=True
                            )
                            embed2, view2 = await self.cog._render_panel(mi.user)
                            await self.cog._edit_panel(mi, embed2, view2)
                            return
                        max_qty = int(item.get("weekly_max") or 0)
                        if max_qty > 0:
                            consumed = await self.cog.db.user_item_consumed_qty(
                                mi.user.id, item["item_id"]
                            )
                            if consumed + qty > max_qty:
                                await mi.followup.send(
                                    f"Weekly limit for {item['name']} is {max_qty}. You have {consumed} this week (pending + fulfilled).",
                                    ephemeral=True,
                                )
                                embed2, view2 = await self.cog._render_panel(mi.user)
                                await self.cog._edit_panel(mi, embed2, view2)
                                return
                        await self.cog.db.add_to_cart(
                            mi.user.id,
                            item["item_id"],
                            item["name"],
                            qty,
                            int(item["price_cp"]),
                            purpose="",
                        )
                        embed2, view2 = await self.cog._render_panel(mi.user)
                        await self.cog._edit_panel(mi, embed2, view2)
                await i.response.send_modal(QuantityModal(self, item))
            select.callback = on_pick
            view.add_item(select)

        # (inline per-line cart controls removed)

        # Row 2: navigation buttons to subviews
        btn_manage_cart = discord.ui.Button(label="ÃƒÂ°Ã…Â¸Ã¢â‚¬ÂºÃ¢â‚¬â„¢ Manage Cart", style=discord.ButtonStyle.primary, custom_id="manage_cart", row=2)
        btn_manage_chars = discord.ui.Button(label="ÃƒÂ°Ã…Â¸Ã¢â‚¬ËœÃ‚Â¤ Add / Manage Characters", style=discord.ButtonStyle.secondary, custom_id="manage_chars", row=2)

        # Normalize labels to ASCII/escaped Unicode
        btn_manage_cart.label = f"{EMOJI_CART} Manage Cart"
        btn_manage_chars.label = "Add / Manage Characters"
        async def on_manage_cart(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            embed2, view2 = await self._render_manage_cart(i.user)
            await self._edit_panel(i, embed2, view2)
        async def on_manage_chars(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            embed2, view2 = await self._render_manage_chars(i.user)
            await self._edit_panel(i, embed2, view2)
        btn_manage_cart.callback = on_manage_cart
        btn_manage_chars.callback = on_manage_chars
        view.add_item(btn_manage_cart)
        view.add_item(btn_manage_chars)
        row = 3
        btn_clear = discord.ui.Button(
            label="ÃƒÂ°Ã…Â¸Ã‚Â§Ã‚Â¹ Clear Cart", style=discord.ButtonStyle.secondary, custom_id="cart_clear", row=row
        )
        btn_order = discord.ui.Button(
            label="ÃƒÂ¢Ã…â€œÃ¢â‚¬Â¦ Order Items",
            style=discord.ButtonStyle.success,
            custom_id="cart_order",
            row=row,
            disabled=not lines,
        )

        # Normalize action button labels
        btn_clear.label = "\U0001F9F9 Clear Cart"
        # Disable Clear Cart when the cart is empty
        btn_clear.disabled = not bool(lines)
        btn_order.label = "\u2705 Order Items"
        async def on_clear(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            await self.db.clear_cart(i.user.id)
            embed2, view2 = await self._render_panel(i.user)
            await self._edit_panel(i, embed2, view2)
        async def on_order(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            cart_now = await self.db.get_cart(i.user.id)
            lines_now = cart_now.get("lines", [])
            if not lines_now:
                return await i.followup.send("Cart is empty.", ephemeral=True)
            active_now = await self.db.get_active_character(i.user.id)
            if not active_now:
                return await i.followup.send(
                    "Please set up a character first (Manage Characters).",
                    ephemeral=True,
                )
            ocid = await self.get_orders_channel_id()
            channel = self.bot.get_channel(ocid)
            if channel is None:
                return await i.followup.send(
                    "Orders channel is not configured correctly.", ephemeral=True
                )
            desc = self._format_line_items(lines_now)
            total = sum(int(ln["qty"]) * int(ln["price_cp"]) for ln in lines_now)
            desc += f"\n\n**Total:** {self.sheet.format_cp(total)}"
            if active_now:
                desc += f"\n**Character:** {active_now}"
            order_embed = discord.Embed(
                title=f"Order \u2014 {i.user}", description=desc, color=discord.Color.orange()
            )
            order_embed = order_embed
            order_msg = await channel.send(embed=order_embed)
            order_id = await self.db.create_order_from_cart(i.user.id, order_msg.id, character_name=str(active_now or ""))
            await order_msg.edit(view=TicketActions(self))

            # Confirm to user
            try:
                await i.followup.send(f"{EMOJI_CHECK} Order sent.", ephemeral=True)
            except Exception:
                pass

            # Post/update receipt in a private thread in this channel
            try:
                if order_id:
                    await self._post_receipt(i, int(order_id), desc)
            except Exception:
                pass
            embed2, view2 = await self._render_panel(i.user)
            await self._edit_panel(i, embed2, view2)
        btn_clear.callback = on_clear
        btn_order.callback = on_order
        view.add_item(btn_clear)
        view.add_item(btn_order)
        return embed, view
    async def _render_manage_cart(self, user: discord.abc.User) -> tuple[discord.Embed, discord.ui.View]:
        cart_info = await self.db.get_cart(user.id)
        lines = cart_info.get("lines", [])
        embed = discord.Embed(
            title="Manage Cart",
            description="Select a line to edit quantity or remove.",
            color=discord.Color.blurple(),
        )
        if lines:
            desc = self._format_line_items(lines[:MAX_OPTIONS], include_ids=True)
            embed.add_field(name="Lines", value=desc, inline=False)
        else:
            embed.add_field(name="Lines", value="(empty)", inline=False)
        view = discord.ui.View(timeout=300)
        if lines:
            options = [
                discord.SelectOption(label=f"{ln['name']} x{ln['qty']}", value=str(ln['id']))
                for ln in lines[:MAX_OPTIONS]
            ]
            line_select = discord.ui.Select(placeholder="Choose a line", options=options, row=0)
            async def on_pick(i: discord.Interaction):

                # Acknowledge without sending extra messages; buttons read the current selection
                await i.response.defer(ephemeral=True)
            line_select.callback = on_pick
            view.add_item(line_select)
            btn_edit = discord.ui.Button(label="ÃƒÂ¢Ã…â€œÃ‚ÂÃƒÂ¯Ã‚Â¸Ã‚Â Edit Qty", style=discord.ButtonStyle.primary, row=1)
            btn_remove = discord.ui.Button(label="ÃƒÂ°Ã…Â¸Ã¢â‚¬â€Ã¢â‚¬Ëœ Remove Line", style=discord.ButtonStyle.danger, row=1)

            # Normalize per-line action labels
            btn_edit.label = "Edit Qty"
            btn_remove.label = "\U0001F5D1 Remove Line"
            async def on_edit(i: discord.Interaction):
                if not line_select.values:
                    return await i.response.send_message("Pick a line first.", ephemeral=True)
                line_id = int(line_select.values[0])
                cart_now = await self.db.get_cart(i.user.id)
                line = next((x for x in cart_now["lines"] if int(x["id"]) == line_id), None)
                if not line:
                    return await i.response.send_message("Line not found.", ephemeral=True)
                class EditQtyModal(discord.ui.Modal, title="Edit Quantity"):
                    def __init__(self, cog: "ShopCog"):
                        super().__init__(timeout=300)
                        self.cog = cog
                        self.qty = discord.ui.TextInput(label=f"New qty for {line['name']}", placeholder=str(line['qty']), max_length=4)
                        self.add_item(self.qty)
                    async def on_submit(self, mi: discord.Interaction):
                        await mi.response.defer(ephemeral=True)
                        try:
                            new_qty = int(float(self.qty.value))
                        except Exception:
                            return await mi.followup.send("Quantity must be a number.", ephemeral=True)
                        if new_qty < 0:
                            return await mi.followup.send("Quantity cannot be negative.", ephemeral=True)

                        # Weekly max enforcement
                        item = await self.cog.db.get_item_by_id(line["item_id"])
                        max_qty = int(item.get("weekly_max") or 0) if item else 0
                        if max_qty > 0 and new_qty > 0:
                            consumed = await self.cog.db.user_item_consumed_qty(mi.user.id, line["item_id"])
                            current = int(line["qty"])  # currently in cart for this line
                            # consumed includes current pending; adjust like original logic
                            projected = consumed - current + new_qty
                            if projected > max_qty:
                                return await mi.followup.send(
                                    f"Weekly limit for {line['name']} is {max_qty}. You have {consumed} this week (pending + fulfilled).",
                                    ephemeral=True,
                                )
                        await self.cog.db.update_cart_qty(mi.user.id, line_id, new_qty)
                        embed2, view2 = await self.cog._render_manage_cart(mi.user)
                        await self.cog._edit_panel(mi, embed2, view2)
                await i.response.send_modal(EditQtyModal(self))
            async def on_remove(i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                if not line_select.values:
                    return await i.followup.send("Pick a line first.", ephemeral=True)
                line_id = int(line_select.values[0])
                await self.db.remove_cart_line(i.user.id, line_id)
                embed2, view2 = await self._render_manage_cart(i.user)
                await self._edit_panel(i, embed2, view2)
            btn_edit.callback = on_edit
            btn_remove.callback = on_remove
            view.add_item(btn_edit)
            view.add_item(btn_remove)
        btn_back = discord.ui.Button(label="Back to Shop", style=discord.ButtonStyle.secondary, row=4)
        async def on_back(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            embed2, view2 = await self._render_panel(i.user)
            await self._edit_panel(i, embed2, view2)
        btn_back.callback = on_back
        view.add_item(btn_back)
        return embed, view
    async def _render_manage_chars(self, user: discord.abc.User) -> tuple[discord.Embed, discord.ui.View]:
        chars = await self.db.list_characters(user.id)
        active = await self.db.get_active_character(user.id)
        embed = discord.Embed(
            title="Manage Characters",
            description=f"Active: {active or '(none)'}",
            color=discord.Color.blurple(),
        )
        if chars:
            embed.add_field(name="Characters", value="\n".join(f"\u2022 {c}" for c in chars[:MAX_OPTIONS]), inline=False)
        else:
            embed.add_field(name="Characters", value="(none)", inline=False)
        view = discord.ui.View(timeout=300)
        if chars:
            options = [discord.SelectOption(label=c[:100], value=c[:100]) for c in chars[:MAX_OPTIONS]]
            char_select = discord.ui.Select(placeholder="Choose a character", options=options, row=0)
        else:

            # Provide a disabled select to show intent without violating Discord's value-length rule
            options = [discord.SelectOption(label="(no characters)", value="none", description="Add one below")]
            char_select = discord.ui.Select(placeholder="Choose a character", options=options, row=0, disabled=True)
        async def on_pick(i: discord.Interaction):
            # Set active character and refresh this view so "Active:" updates
            await i.response.defer(ephemeral=True)
            val = char_select.values[0]
            if val:
                await self.db.set_active_character(i.user.id, val)
            try:
                embed2, view2 = await self._render_manage_chars(i.user)
                await self._edit_panel(i, embed2, view2)
            except Exception:
                pass
        char_select.callback = on_pick
        view.add_item(char_select)
        btn_rename = discord.ui.Button(label="Rename", style=discord.ButtonStyle.primary, row=1, disabled=not bool(chars))
        btn_delete = discord.ui.Button(label="Delete", style=discord.ButtonStyle.danger, row=1, disabled=not bool(chars))
        btn_add = discord.ui.Button(label="Add New", style=discord.ButtonStyle.success, row=2)
        btn_back = discord.ui.Button(label="Back to Shop", style=discord.ButtonStyle.secondary, row=4)
        async def on_rename(i: discord.Interaction):

            # Use current selection; if none, fall back to active
            target = char_select.values[0] if (char_select.values and char_select.values[0]) else (active or "")
            if not target:
                return await i.response.send_message("Pick a character first.", ephemeral=True)
            old = target
            class RenameModal(discord.ui.Modal, title="Rename Character"):
                def __init__(self, cog: "ShopCog"):
                    super().__init__(timeout=300)
                    self.cog = cog
                    self.name = discord.ui.TextInput(label="New name", max_length=12)
                    self.add_item(self.name)
                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    raw = str(self.name.value).strip()
                    try:
                        new = normalize_character_name(raw)
                    except ValueError as e:
                        return await mi.followup.send(str(e), ephemeral=True)
                    await self.cog.db.rename_character(mi.user.id, old, new)
                    await self.cog.db.set_active_character(mi.user.id, new)
                    # If an open order exists for this user attached to the old character, update it and its embeds
                    try:
                        order = await self.cog.db.get_open_order_for_user(mi.user.id)
                        if order and str(order.get("character_name") or "") == str(old):
                            await self.cog.db.update_order_character_name(int(order["order_id"]), new)
                            # Update the orders channel ticket description's Character line
                            ocid = await self.cog.get_orders_channel_id()
                            ch = mi.guild.get_channel(ocid) if mi.guild else None
                            if ch and int(order.get("message_id") or 0):
                                try:
                                    msg = await ch.fetch_message(int(order["message_id"]))
                                    emb = msg.embeds[0] if msg.embeds else discord.Embed(title="Order")
                                    desc = emb.description or ""
                                    if "**Character:**" in desc:
                                        # Replace the Character line
                                        parts = desc.split("\n")
                                        for idx, line in enumerate(parts):
                                            if line.strip().startswith("**Character:**"):
                                                parts[idx] = f"**Character:** {new}"
                                                break
                                        emb.description = "\n".join(parts)
                                    await msg.edit(embed=emb)
                                except Exception:
                                    pass
                            # Update receipt thread message description similarly
                            try:
                                thr = await self.cog.db.get_order_thread(int(order["order_id"]))
                                thread_id = int(thr.get("thread_channel_id") or 0)
                                msg_id = int(thr.get("thread_message_id") or 0)
                                if thread_id and msg_id and mi.guild:
                                    tchan = mi.guild.get_channel(thread_id)
                                    if tchan is None:
                                        try:
                                            tchan = await mi.guild.fetch_channel(thread_id)
                                        except Exception:
                                            tchan = None
                                    if isinstance(tchan, discord.Thread):
                                        try:
                                            tmsg = await tchan.fetch_message(msg_id)
                                            temb = tmsg.embeds[0] if tmsg.embeds else discord.Embed(title="Order Receipt")
                                            tdesc = temb.description or ""
                                            if "**Character:**" in tdesc:
                                                parts = tdesc.split("\n")
                                                for idx, line in enumerate(parts):
                                                    if line.strip().startswith("**Character:**"):
                                                        parts[idx] = f"**Character:** {new}"
                                                        break
                                                temb.description = "\n".join(parts)
                                            await tmsg.edit(embed=temb)
                                        except Exception:
                                            pass
                            except Exception:
                                pass
                    except Exception:
                        # Swallow any unexpected errors while updating related order artifacts
                        # (ticket message and receipt thread) after a rename.
                        pass
                    embed2, view2 = await self.cog._render_manage_chars(mi.user)
                    await self.cog._edit_panel(mi, embed2, view2)
            await i.response.send_modal(RenameModal(self))
        async def on_delete(i: discord.Interaction):

            # Use current selection; if none, fall back to active
            target = char_select.values[0] if (char_select.values and char_select.values[0]) else (active or "")
            if not target:
                return await i.response.send_message("Pick a character first.", ephemeral=True)
            view_confirm = discord.ui.View(timeout=60)
            b_yes = discord.ui.Button(label="Yes", style=discord.ButtonStyle.danger)
            b_no = discord.ui.Button(label="No", style=discord.ButtonStyle.secondary)
            async def yes_cb(ii: discord.Interaction):
                await ii.response.defer(ephemeral=True)
                await self.db.delete_character(ii.user.id, target)
                # If an open order exists for this user attached to this character, cancel it and update embeds
                try:
                    order = await self.db.get_open_order_for_user(ii.user.id)
                    if order and str(order.get("character_name") or "") == str(target):
                        lines = await self.db.get_lines(int(order["order_id"]))
                        try:
                            await self.sheet.log_lines_to_requests(
                                lines=lines,
                                discord_id=int(order.get("user_id") or ii.user.id),
                                discord_name=str(ii.user),
                                ticket_id=int(order.get("message_id") or 0),
                                status="Cancelled",
                                assigned_to=str(ii.user),
                                decrement_stock=False,
                            )
                        except Exception:
                            pass
                        await self.db.close_order(int(order["order_id"]), "cancelled")
                        # Update order ticket
                        try:
                            ocid = await self.get_orders_channel_id()
                            ch = ii.guild.get_channel(ocid) if ii.guild else None
                            if ch and int(order.get("message_id") or 0):
                                msg = await ch.fetch_message(int(order["message_id"]))
                                emb = msg.embeds[0] if msg.embeds else discord.Embed(title="Order")
                                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                                self._set_status_field(emb, f"{EMOJI_CANCEL} Cancelled (character deleted) by {ii.user} at {ts}")
                                await msg.edit(embed=emb, view=None)
                        except Exception:
                            pass
                        # Update receipt thread if present
                        try:
                            thr = await self.db.get_order_thread(int(order["order_id"]))
                            thread_id = int(thr.get("thread_channel_id") or 0)
                            msg_id = int(thr.get("thread_message_id") or 0)
                            if thread_id and msg_id and ii.guild:
                                tchan = ii.guild.get_channel(thread_id)
                                if tchan is None:
                                    try:
                                        tchan = await ii.guild.fetch_channel(thread_id)
                                    except Exception:
                                        tchan = None
                                if isinstance(tchan, discord.Thread):
                                    try:
                                        tmsg = await tchan.fetch_message(msg_id)
                                        temb = tmsg.embeds[0] if tmsg.embeds else discord.Embed(title="Order Receipt")
                                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                                        self._set_status_field(temb, f"{EMOJI_CANCEL} Cancelled (character deleted) by {ii.user} at {ts}")
                                        await tmsg.edit(embed=temb, view=None)
                                    except Exception:
                                        pass
                        except Exception:
                            pass
                except Exception:
                    # Ensure any issues during order cancellation updates don't break the UI refresh
                    pass
                embed2, view2 = await self._render_manage_chars(ii.user)
                await self._edit_panel(ii, embed2, view2)
            async def no_cb(ii: discord.Interaction):
                await ii.response.defer(ephemeral=True)
                await ii.followup.send("Cancelled.", ephemeral=True)
            b_yes.callback = yes_cb
            b_no.callback = no_cb
            view_confirm.add_item(b_yes)
            view_confirm.add_item(b_no)
            await i.response.send_message(f"Delete {target}?", view=view_confirm, ephemeral=True)
        async def on_add(i: discord.Interaction):
            class AddCharModal(discord.ui.Modal, title="Add Character"):
                def __init__(self, cog: "ShopCog"):
                    super().__init__(timeout=300)
                    self.cog = cog
                    self.name = discord.ui.TextInput(label="Character Name", max_length=12)
                    self.add_item(self.name)
                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    raw = str(self.name.value).strip()
                    try:
                        name = normalize_character_name(raw)
                    except ValueError as e:
                        return await mi.followup.send(str(e), ephemeral=True)
                    await self.cog.db.add_character(mi.user.id, name)
                    await self.cog.db.set_active_character(mi.user.id, name)
                    embed2, view2 = await self.cog._render_manage_chars(mi.user)
                    await self.cog._edit_panel(mi, embed2, view2)
            await i.response.send_modal(AddCharModal(self))
        async def on_back(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            embed2, view2 = await self._render_panel(i.user)
            await self._edit_panel(i, embed2, view2)
        btn_rename.callback = on_rename
        btn_delete.callback = on_delete
        btn_add.callback = on_add
        btn_back.callback = on_back
        view.add_item(btn_rename)
        view.add_item(btn_delete)
        view.add_item(btn_add)
        view.add_item(btn_back)
        return embed, view

    # ---------- commands ----------
    # Removed the public /shop command. Use the pinned "Open Shop" button instead.
    @app_commands.command(name="shopkeeper_set_orders_channel", description="Set the Orders/Tickets channel")
    @is_shopkeeper()
    async def shopkeeper_set_orders_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        await self.db.set_orders_channel_id(int(channel.id))
        await interaction.followup.send(f"Orders channel set to {channel.mention}.", ephemeral=True)
    @app_commands.command(name="shopkeeper_setup_shop", description="Select the Shop channel and create/pin the shop window")
    @is_shopkeeper()
    async def shopkeeper_setup_shop(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        await self.db.set_shop_channel_id(int(channel.id))

        # Create or update the pinned shop home message
        await self.ensure_shop_home(guild=interaction.guild)
        await interaction.followup.send(f"Shop window initialized in {channel.mention} and pinned (if permitted).", ephemeral=True)
    @app_commands.command(
        name="shopkeeper_sync_prices",
        description="Pull the current Storefront from Sheets into the bot (names/prices/weeklies; no stock).",
    )
    @is_shopkeeper()
    async def shopkeeper_sync_prices(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        rows = await asyncio.to_thread(self.sheet.get_storefront)
        items = []
        for r in rows:
            items.append(
                {
                    "item_id": r.get("item_id")
                    or (r.get("name", "").lower().replace(" ", "-") or "item"),
                    "name": r["name"],
                    "price_cp": int(r.get("price_cp") or 0),
                    "weekly_max": int(r.get("weekly_max") or 0),
                    "note": r.get("note", ""),
                    "category": r.get("category", ""),
                    "for_sale": 1,
                }
            )
        n = await self.db.upsert_items(items)

        # Clean message without mojibake + early return to skip old text
        await interaction.followup.send(
            f"{EMOJI_CHECK} Synced {n} item(s) from Sheets into the bot.", ephemeral=True
        )
        return
        await interaction.followup.send(
            f"{EMOJI_CHECK} Synced {n} item(s) from Sheets into the bot.", ephemeral=True
        )
    @app_commands.command(name="shopkeeper_window", description="Open the Shopkeeper admin panel")
    @is_shopkeeper()
    async def shopkeeper_window(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        embed = discord.Embed(title="Shopkeeper Window", description="Admin controls for the guild shop.")
        wd = await self.db.get_setting("weekly_reset_weekday")
        tm = await self.db.get_setting("weekly_reset_time")
        last = await self.db.get_last_weekly_reset_ts()
        info = []
        if wd and tm:
            info.append(f"Scheduled weekly reset: weekday={wd} at {tm} UTC")
        if last:
            dt = datetime.fromtimestamp(int(last), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            info.append(f"Last weekly reset: {dt}")
        if info:
            embed.add_field(name="Weekly Maintenance", value="\n".join(info), inline=False)

        view = discord.ui.View()
        btn_add = discord.ui.Button(label="Add New Item", style=discord.ButtonStyle.primary)
        btn_sync = discord.ui.Button(label="Sync Now", style=discord.ButtonStyle.secondary)
        btn_sched = discord.ui.Button(label="Set Weekly Reset", style=discord.ButtonStyle.secondary)
        btn_reset = discord.ui.Button(label="Reset Weekly Counters Now", style=discord.ButtonStyle.danger)

        async def on_add(i: discord.Interaction):
            class AddItemModal(discord.ui.Modal, title="Add New Item"):
                def __init__(self, cog: "ShopCog"):
                    super().__init__(timeout=300)
                    self.cog = cog
                    self.name = discord.ui.TextInput(label="Item Name", max_length=100)
                    self.category = discord.ui.TextInput(label="Category", required=False, max_length=50)
                    self.price = discord.ui.TextInput(label="Price (cp or g.s)", placeholder="1250 or 2.50", max_length=20)
                    self.weekly = discord.ui.TextInput(label="Weekly Max (0=unlimited)", default="0", max_length=6)
                    self.stock = discord.ui.TextInput(label="Initial Stock", default="0", max_length=6)
                    self.for_sale = discord.ui.TextInput(label="For Sale? (yes/no)", default="yes", max_length=5)
                    self.recipe = discord.ui.TextInput(label="Recipe (optional)", style=discord.TextStyle.paragraph, required=False, placeholder="name1:qty1, name2:qty2")
                    for item in (self.name, self.category, self.price, self.weekly, self.stock, self.for_sale, self.recipe):
                        self.add_item(item)
                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    name = str(self.name.value).strip()
                    category = str(self.category.value or "").strip()
                    price_cp = parse_price_to_cp(self.price.value, copper_per_gold=int(os.getenv("COPPER_PER_GOLD", "10000")))
                    try:
                        weekly_max = int(float(self.weekly.value))
                    except Exception:
                        weekly_max = 0
                    try:
                        stock = int(float(self.stock.value))
                    except Exception:
                        stock = 0
                    for_sale = str(self.for_sale.value or "yes").strip().lower() in ("y", "yes", "true", "1")
                    # Add to Inventory and get item_id
                    try:
                        item_id = await self.cog.sheet.add_inventory_item(
                            name=name,
                            category=category,
                            price_cp=int(price_cp),
                            weekly_max=int(weekly_max),
                            stock=int(stock),
                            note="",
                            for_sale=bool(for_sale),
                            recipe_id="",
                        )
                    except Exception as e:
                        return await mi.followup.send(f"Failed to add to Inventory: {e}", ephemeral=True)
                    # Try to ensure Storefront has it as well
                    try:
                        await self.cog.sheet.add_or_update_storefront_item(
                            item_id=item_id,
                            name=name,
                            price_cp=int(price_cp),
                            weekly_max=int(weekly_max),
                            note="",
                            category=category,
                            for_sale=bool(for_sale),
                        )
                    except Exception:
                        pass
                    # Upsert locally
                    await self.cog.db.upsert_items([
                        {
                            "item_id": item_id,
                            "name": name,
                            "price_cp": int(price_cp),
                            "weekly_max": int(weekly_max),
                            "note": "",
                            "category": category,
                            "for_sale": 1 if for_sale else 0,
                        }
                    ])
                    # Recipe parse
                    reagents = []
                    txt = str(self.recipe.value or "").strip()
                    if txt:
                        try:
                            parts = [p.strip() for p in txt.split(",") if p.strip()]
                            for p in parts:
                                if ":" in p:
                                    nm, q = p.split(":", 1)
                                elif "x" in p.lower():
                                    nm, q = p.lower().split("x", 1)
                                else:
                                    nm, q = p, "1"
                                try:
                                    qty = int(float(q.strip()))
                                except Exception:
                                    qty = 1
                                reagents.append({"name": nm.strip(), "qty": qty})
                        except Exception:
                            reagents = []
                    if reagents:
                        try:
                            await self.cog.sheet.upsert_recipe(item_id, reagents)
                        except Exception:
                            pass
                    await mi.followup.send(f"{EMOJI_CHECK} Added item '{name}' (ID: {item_id}).", ephemeral=True)
            await i.response.send_modal(AddItemModal(self))

        async def on_sync(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            try:
                rows = await asyncio.to_thread(self.sheet.get_storefront)
                items = []
                for r in rows:
                    if not r.get("name"):
                        continue
                    items.append(
                        {
                            "item_id": r.get("item_id") or r.get("name"),
                            "name": r.get("name"),
                            "price_cp": int(r.get("price_cp") or 0),
                            "weekly_max": int(r.get("weekly_max") or 0),
                            "note": r.get("note", ""),
                            "category": r.get("category", ""),
                            "for_sale": 1,
                        }
                    )
                n = await self.db.upsert_items(items)
                await i.followup.send(f"{EMOJI_CHECK} Synced {n} item(s) from Storefront.", ephemeral=True)
            except Exception as e:
                await i.followup.send(f"Sync failed: {e}", ephemeral=True)

        async def on_sched(i: discord.Interaction):
            class ScheduleModal(discord.ui.Modal, title="Set Weekly Reset Schedule"):
                def __init__(self, cog: "ShopCog"):
                    super().__init__(timeout=300)
                    self.cog = cog
                    self.weekday = discord.ui.TextInput(label="Weekday (0=Mon..6=Sun)", default="0", max_length=1)
                    self.time = discord.ui.TextInput(label="Time UTC (HH:MM)", default="02:00", max_length=5)
                    self.add_item(self.weekday)
                    self.add_item(self.time)
                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    wd = str(self.weekday.value).strip()
                    tm = str(self.time.value).strip()
                    try:
                        wdi = int(wd)
                        if wdi < 0 or wdi > 6:
                            raise ValueError
                    except Exception:
                        return await mi.followup.send("Invalid weekday. Use 0-6.", ephemeral=True)
                    try:
                        hh, mm = [int(x) for x in tm.split(":", 1)]
                        if hh < 0 or hh > 23 or mm < 0 or mm > 59:
                            raise ValueError
                    except Exception:
                        return await mi.followup.send("Invalid time. Use HH:MM 24h.", ephemeral=True)
                    await self.cog.db.set_setting("weekly_reset_weekday", str(wdi))
                    await self.cog.db.set_setting("weekly_reset_time", f"{hh:02d}:{mm:02d}")
                    await mi.followup.send(f"{EMOJI_CHECK} Weekly reset set to weekday {wdi} at {hh:02d}:{mm:02d} UTC.", ephemeral=True)
            await i.response.send_modal(ScheduleModal(self))

        async def on_reset(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            now_ts = int(datetime.now(timezone.utc).timestamp())
            await self.db.set_last_weekly_reset_ts(now_ts)
            await i.followup.send(f"{EMOJI_CHECK} Weekly counters reset.", ephemeral=True)

        btn_add.callback = on_add
        btn_sync.callback = on_sync
        btn_sched.callback = on_sched
        btn_reset.callback = on_reset
        for b in (btn_add, btn_sync, btn_sched, btn_reset):
            view.add_item(b)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)
    @app_commands.command(
        name="shop_factoryreset",
        description="[DEBUG] Wipe local database (items, carts, orders, characters).",
    )
    @is_shopkeeper()
    async def shop_factoryreset(self, interaction: discord.Interaction):
        if not self.debug_mode:
            return await interaction.response.send_message(
                "Factory reset is disabled. Set DEBUG_MODE=true to enable.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        await self.db.factory_reset()

        # Clean message without mojibake + early return to skip old text
        await interaction.followup.send(f"{EMOJI_CHECK} Local database reset.", ephemeral=True)
        return
        await interaction.followup.send(f"{EMOJI_CHECK} Local database reset.", ephemeral=True)

# ---------- extension entry point ----------

async def setup(bot: commands.Bot):
    cog = ShopCog(bot)
    await bot.add_cog(cog)
    bot.add_view(TicketActions(cog))  # register persistent view

    # persistent home view
    home = ShopHomeView(cog)
    cog._home_view = home
    bot.add_view(home)
    bot.loop.create_task(cog.initial_sync())

    # Ensure the shop home exists/pinned if configured
    async def _late_ensure():
        try:
            await asyncio.sleep(2)
            await cog.ensure_shop_home()
        except Exception:
            pass
    bot.loop.create_task(_late_ensure())

# ---------- persistent home view ----------

class ShopHomeView(discord.ui.View):
    def __init__(self, cog: "ShopCog"):
        super().__init__(timeout=None)
        self.cog = cog

        # Add a visible button with a stable custom_id to be persistent
        self.open_btn = discord.ui.Button(label="Open Shop", style=discord.ButtonStyle.primary, custom_id="shop_open")
        self.open_btn.callback = self.on_open
        self.add_item(self.open_btn)
    async def on_open(self, interaction: discord.Interaction):
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception:
            pass

        # Force a fresh ephemeral panel each time the user clicks Open Shop,

        # so dismissing the old one never blocks reopening.
        try:
            self.cog.panels.pop(int(interaction.user.id), None)
        except Exception:
            pass
        await self.cog._ensure_panel(interaction)
        embed, view = await self.cog._render_panel(interaction.user)
        await self.cog._edit_panel(interaction, embed, view)
