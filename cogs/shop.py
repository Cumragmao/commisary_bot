# cogs/shop.py
import os
import asyncio
from datetime import datetime, timezone, timedelta
import discord
from discord import app_commands
from discord.ext import commands
from typing import Optional, Any
from sheets.manager import SheetManager
from utils.db import DB
from utils.validation import normalize_character_name

SHEET_NAME = os.getenv("GOOGLE_SHEET_NAME", "Stonewall_Commisary")

# UI limits / constants
MAX_OPTIONS = 25  # Discord max options per select
EMOJI_CART = "\U0001F6D2"  # ??
EMOJI_CANCEL = "\U0001F6D1"  # ??
EMOJI_CHECK = "\u2705"  # ?z
EMOJI_PRESET = "\U0001F4C2"  # Folder icon for presets
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

class TicketActions(discord.ui.View):
    def __init__(self, cog: "ShopCog"):
        super().__init__(timeout=None)
        self.cog = cog
    async def _ensure_shopkeeper(self, i: discord.Interaction) -> bool:
        if not isinstance(i.user, discord.Member):
            return False
        return await self.cog.is_shopkeeper_member(i.user)

    async def _set_controls_disabled(self, message: Optional[discord.Message], disabled: bool) -> None:
        if message is None:
            return
        changed = False
        for child in self.children:
            if hasattr(child, "disabled") and child.disabled != disabled:
                child.disabled = disabled
                changed = True
        if changed:
            try:
                await message.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(style=discord.ButtonStyle.success, label="Fulfill", custom_id="order_fulfill")
    async def fulfill(self, i: discord.Interaction, button: discord.ui.Button):
        await i.response.defer(ephemeral=True)
        if not await self._ensure_shopkeeper(i):
            return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
        order = await self.cog.db.get_order_by_message(i.message.id)
        if not order:
            return await i.followup.send("Order not found.", ephemeral=True)
        order_id = int(order["order_id"])
        owner_id = int(order.get("user_id") or 0)
        lines = await self.cog.db.get_lines(order_id)
        # Resolve a readable Discord name for the buyer
        buyer_name = await self.cog._resolve_user_name(i.guild, int(order["user_id"]))
        await self._set_controls_disabled(i.message, True)
        try:
            await self.cog.sheet.log_lines_to_requests(
                lines=lines,
                discord_id=int(order["user_id"]),
                discord_name=buyer_name,
                ticket_id=i.message.id,
                status="Fulfilled",
                assigned_to=str(i.user),
                decrement_stock=True,
            )
            # Track fulfilled quantities for weekly caps
            try:
                await self.cog.db.inc_weekly_totals_for_order(order_id)
            except Exception:
                pass
            await self.cog.db.close_order(order_id, "fulfilled")

            # Edit the ticket embed and remove buttons so it can't be double-processed
            try:
                emb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order")
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                self.cog._set_status_field(emb, f"{EMOJI_CHECK} Fulfilled by {i.user} at {ts}")
                await i.message.edit(
                    embed=emb,
                    view=OrderPresetShortcutView(self.cog, order_id, owner_id),
                )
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
                            await tmsg.edit(
                                embed=temb,
                                view=OrderPresetShortcutView(self.cog, order_id, owner_id),
                            )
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
        except Exception:
            await self._set_controls_disabled(i.message, False)
            raise

    @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel", custom_id="order_cancel")
    async def cancel(self, i: discord.Interaction, button: discord.ui.Button):
        await i.response.defer(ephemeral=True)
        if not await self._ensure_shopkeeper(i):
            return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
        order = await self.cog.db.get_order_by_message(i.message.id)
        if not order:
            return await i.followup.send("Order not found.", ephemeral=True)
        order_id = int(order["order_id"])
        owner_id = int(order.get("user_id") or 0)

        # No logging to Sheets for cancelled tickets
        await self.cog.db.close_order(order_id, "cancelled")

        # Edit the ticket embed and remove buttons so it can't be double-processed
        try:
            emb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(emb, f"{EMOJI_CANCEL} Cancelled by {i.user} at {ts}")
            await i.message.edit(
                embed=emb,
                view=OrderPresetShortcutView(self.cog, order_id, owner_id),
            )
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
                        await tmsg.edit(
                            embed=temb,
                            view=OrderPresetShortcutView(self.cog, order_id, owner_id),
                        )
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
                await msg.edit(
                    embed=emb,
                    view=OrderPresetShortcutView(self.cog, self.order_id, self.owner_id),
                )
        except Exception:
            pass

        # Update this receipt thread message
        try:
            temb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order Receipt")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(temb, f"{EMOJI_CANCEL} Cancelled by {i.user} (edit) at {ts}")
            await i.message.edit(
                embed=temb,
                view=OrderPresetShortcutView(self.cog, self.order_id, self.owner_id),
            )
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
                await msg.edit(
                    embed=emb,
                    view=OrderPresetShortcutView(self.cog, self.order_id, self.owner_id),
                )
        except Exception:
            pass

        # Update this thread receipt
        try:
            temb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order Receipt")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            self.cog._set_status_field(temb, f"{EMOJI_CANCEL} Cancelled by {i.user} at {ts}")
            await i.message.edit(
                embed=temb,
                view=OrderPresetShortcutView(self.cog, self.order_id, self.owner_id),
            )
        except Exception:
            pass

    @discord.ui.button(
        style=discord.ButtonStyle.primary,
        label=f"{EMOJI_PRESET} Add to Presets",
        custom_id="user_save_preset",
        row=1,
    )
    async def user_save_preset(self, i: discord.Interaction, _: discord.ui.Button):
        if int(i.user.id) != int(self.owner_id):
            return await i.response.send_message(
                "Only the order owner can save this preset.",
                ephemeral=True,
            )
        order = await self.cog.db.get_order_by_id(self.order_id)
        if not order:
            return await i.response.send_message("Order not found.", ephemeral=True)
        default_name = str(order.get("character_name") or f"Order {self.order_id}")
        await i.response.send_modal(
            SaveOrderPresetModal(
                self.cog,
                self.order_id,
                self.owner_id,
                default_name=default_name[:80],
                default_character=str(order.get("character_name") or ""),
            )
        )

class SavePresetModal(discord.ui.Modal):
    def __init__(self, cog: "ShopCog", default_character: str = "", default_name: str = ""):
        super().__init__(title="Save Current Cart", timeout=300)
        self.cog = cog
        self.name = discord.ui.TextInput(label="Preset name", max_length=80, default=default_name or "")
        self.character = discord.ui.TextInput(
            label="Character name",
            default=default_character or "",
            required=False,
            max_length=12,
        )
        self.add_item(self.name)
        self.add_item(self.character)

    async def on_submit(self, mi: discord.Interaction):
        await mi.response.defer(ephemeral=True)
        snapshot = await self.cog.db.get_cart(mi.user.id)
        if not snapshot.get("lines"):
            await mi.followup.send("Your cart is empty.", ephemeral=True)
            return
        try:
            preset_id = await self.cog.db.create_cart_preset_from_cart(
                mi.user.id,
                self.name.value,
                self.character.value,
            )
        except ValueError as exc:
            await mi.followup.send(str(exc), ephemeral=True)
            return
        filters = self.cog._panel_filters.setdefault(mi.user.id, {})
        filters["preset_id"] = str(preset_id)
        embed2, view2 = await self.cog._render_presets(mi.user)
        await self.cog._edit_panel(mi, embed2, view2)
        await mi.followup.send(
            f"Preset '{self.name.value.strip() or 'Unnamed'}' saved.",
            ephemeral=True,
        )


class SaveOrderPresetModal(discord.ui.Modal):
    def __init__(
        self,
        cog: "ShopCog",
        order_id: int,
        owner_id: int,
        *,
        default_name: str = "",
        default_character: str = "",
    ):
        super().__init__(title="Save Order as Preset", timeout=300)
        self.cog = cog
        self.order_id = int(order_id)
        self.owner_id = int(owner_id)
        self.name = discord.ui.TextInput(
            label="Preset name",
            default=default_name or "",
            max_length=80,
        )
        self.character = discord.ui.TextInput(
            label="Character name",
            default=default_character or "",
            required=False,
            max_length=12,
        )
        self.add_item(self.name)
        self.add_item(self.character)

    async def on_submit(self, mi: discord.Interaction):
        await mi.response.defer(ephemeral=True)
        if int(mi.user.id) != self.owner_id:
            await mi.followup.send(
                "Only the order owner can save this preset.",
                ephemeral=True,
            )
            return
        order = await self.cog.db.get_order_by_id(self.order_id)
        if not order:
            await mi.followup.send("Order not found.", ephemeral=True)
            return
        lines = await self.cog.db.get_lines(self.order_id)
        if not lines:
            await mi.followup.send("Order has no items.", ephemeral=True)
            return
        try:
            preset_id = await self.cog.db.create_cart_preset_from_lines(
                mi.user.id,
                self.name.value,
                self.character.value,
                lines,
            )
        except ValueError as exc:
            await mi.followup.send(str(exc), ephemeral=True)
            return
        filters = self.cog._panel_filters.setdefault(mi.user.id, {})
        filters["preset_id"] = str(preset_id)
        embed2, view2 = await self.cog._render_presets(mi.user)
        await self.cog._edit_panel(mi, embed2, view2)
        await mi.followup.send(
            f"Preset '{self.name.value.strip() or 'Unnamed'}' saved from order.",
            ephemeral=True,
        )

class OrderPresetShortcutView(discord.ui.View):
    def __init__(self, cog: "ShopCog", order_id: int, owner_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.order_id = int(order_id)
        self.owner_id = int(owner_id)

    @discord.ui.button(
        style=discord.ButtonStyle.primary,
        label=f"{EMOJI_PRESET} Add to Presets",
        custom_id="order_save_preset_closed",
    )
    async def save_preset(self, i: discord.Interaction, _: discord.ui.Button):
        if int(i.user.id) != self.owner_id:
            return await i.response.send_message(
                "Only the order owner can save this preset.",
                ephemeral=True,
            )
        order = await self.cog.db.get_order_by_id(self.order_id)
        if not order:
            return await i.response.send_message("Order not found.", ephemeral=True)
        default_name = str(order.get("character_name") or f"Order {self.order_id}")
        await i.response.send_modal(
            SaveOrderPresetModal(
                self.cog,
                self.order_id,
                self.owner_id,
                default_name=default_name[:80],
                default_character=str(order.get("character_name") or ""),
            )
        )

class ShopCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        creds = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.sheet = SheetManager(SHEET_NAME, credentials_file=creds)
        self.db = DB(path=os.getenv("DB_PATH", "data/commisary.db"))
        self.panels: dict[int, int] = {}  # user_id -> ephemeral panel message_id
        self._panel_filters: dict[int, dict[str, str]] = {}  # ephemeral per-user UI filters
        self._home_view: Optional["ShopHomeView"] = None
        self._role_cache: dict[str, tuple[float, list[int]]] = {}
        self._weekly_reset_task: asyncio.Task | None = None
        self._weekly_reset_lock = asyncio.Lock()

    # ---------- helpers ----------
    async def _resolve_user_name(self, guild: Optional[discord.Guild], user_id: int) -> str:
        """Resolve a human-readable Discord display name for a user id.
        Falls back to empty string if it cannot be resolved."""
        try:
            if not guild:
                return ""
            m = guild.get_member(user_id)
            if m is None:
                try:
                    m = await guild.fetch_member(user_id)
                except Exception:
                    m = None
            if m is not None:
                return getattr(m, "display_name", None) or getattr(m, "name", None) or str(m)
        except Exception:
            pass
        return ""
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

    def _invalidate_role_cache(self, key: str | None = None) -> None:
        if key is None:
            self._role_cache.clear()
        else:
            self._role_cache.pop(key, None)

    async def _get_role_ids(self, cache_key: str) -> list[int]:
        now = asyncio.get_running_loop().time()
        cached = self._role_cache.get(cache_key)
        if cached and now - cached[0] < 60:
            return cached[1]
        if cache_key == "shopkeeper":
            role_ids = await self.db.get_shopkeeper_role_ids()
        elif cache_key == "admin":
            role_ids = await self.db.get_admin_role_ids()
        else:
            role_ids = []
        self._role_cache[cache_key] = (now, role_ids)
        return role_ids

    async def is_shopkeeper_member(self, member: discord.Member) -> bool:
        role_ids = await self._get_role_ids("shopkeeper")
        if not role_ids:
            return False
        try:
            return any(role.id in role_ids for role in getattr(member, "roles", []))
        except Exception:
            return False

    async def is_admin_member(self, member: discord.Member) -> bool:
        role_ids = await self._get_role_ids("admin")
        if role_ids:
            try:
                if any(role.id in role_ids for role in getattr(member, "roles", [])):
                    return True
            except Exception:
                pass
        perms = getattr(member, "guild_permissions", None)
        return bool(perms and perms.manage_guild)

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
                        "for_sale": 1 if r.get("for_sale", True) else 0,
                    }
                )
            n = await self.db.upsert_items(items)
            print(f"[shop] First-run sync complete: {n} item(s).")
        except Exception as e:
            print(f"[shop] First-run sync FAILED: {e}")

    # ---------- settings helpers ----------
    async def get_orders_channel_id(self) -> int:
        return await self.db.get_orders_channel_id()
    async def get_shop_channel_id(self) -> int:
        return await self.db.get_shop_channel_id()

    def start_background_tasks(self) -> None:
        if self._weekly_reset_task is None or self._weekly_reset_task.done():
            self._weekly_reset_task = self.bot.loop.create_task(self._weekly_reset_watcher())

    def cog_unload(self) -> None:
        task = self._weekly_reset_task
        if task:
            task.cancel()

    def _compute_next_reset(self, schedule: dict[str, int], reference: datetime) -> datetime:
        reference = reference.astimezone(timezone.utc)
        target = reference.replace(hour=schedule["hour"], minute=schedule["minute"], second=0, microsecond=0)
        days_ahead = (schedule["weekday"] - target.weekday()) % 7
        target = target + timedelta(days=days_ahead)
        if target <= reference:
            target += timedelta(days=7)
        return target

    async def _execute_weekly_reset(self, *, reason: str) -> None:
        async with self._weekly_reset_lock:
            try:
                await self.sheet.set_last_reset_date_today()
            except Exception as exc:
                print(f"[weekly-reset] Failed to update Sheets: {exc}")
            await self.db.clear_weekly_totals()
            ts = int(datetime.now(timezone.utc).timestamp())
            await self.db.set_setting("weekly_reset_last", str(ts))
            print(f"[weekly-reset] Weekly totals cleared ({reason}).")

    async def _evaluate_weekly_reset_schedule(self) -> None:
        schedule = await self.db.get_weekly_reset_schedule()
        if not schedule:
            await self.db.set_weekly_reset_next(None)
            return
        now = datetime.now(timezone.utc)
        next_ts = await self.db.get_weekly_reset_next()
        next_dt = None
        if next_ts:
            try:
                next_dt = datetime.fromtimestamp(next_ts, tz=timezone.utc)
            except Exception:
                next_dt = None
        if next_dt is None or next_dt <= now:
            next_dt = self._compute_next_reset(schedule, reference=now)
            await self.db.set_weekly_reset_next(int(next_dt.timestamp()))
        if now + timedelta(seconds=5) < next_dt:
            return
        await self._execute_weekly_reset(reason="scheduled")
        refreshed = datetime.now(timezone.utc)
        new_next = self._compute_next_reset(schedule, reference=refreshed + timedelta(seconds=1))
        await self.db.set_weekly_reset_next(int(new_next.timestamp()))

    async def _weekly_reset_watcher(self) -> None:
        await self.bot.wait_until_ready()
        try:
            while not self.bot.is_closed():
                try:
                    await self._evaluate_weekly_reset_schedule()
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    print(f"[weekly-reset] watcher error: {exc}")
                await asyncio.sleep(60)
        except asyncio.CancelledError:
            pass

    async def sync_storefront_from_sheets(self) -> int:
        rows = await asyncio.to_thread(self.sheet.get_storefront)
        items = [
            {
                "item_id": r.get("item_id") or (r.get("name", "").lower().replace(" ", "-") or "item"),
                "name": r["name"],
                "price_cp": int(r.get("price_cp") or 0),
                "weekly_max": int(r.get("weekly_max") or 0),
                "note": r.get("note", ""),
                "category": r.get("category", ""),
                "for_sale": 1 if r.get("for_sale", True) else 0,
            }
            for r in rows
        ]
        return await self.db.upsert_items(items)

    async def run_manual_weekly_reset(self) -> None:
        await self._execute_weekly_reset(reason="manual")
        schedule = await self.db.get_weekly_reset_schedule()
        if schedule:
            next_dt = self._compute_next_reset(schedule, reference=datetime.now(timezone.utc) + timedelta(seconds=1))
            await self.db.set_weekly_reset_next(int(next_dt.timestamp()))

    async def factory_reset_database(
        self,
        *,
        delete_discord_content: bool = False,
        guild: Optional[discord.Guild] = None,
    ) -> dict[str, Any]:
        errors: list[str] = []
        cleanup_targets: dict[str, Any] | None = None
        if delete_discord_content:
            try:
                cleanup_targets = await self._collect_factory_reset_cleanup_targets()
            except Exception as exc:
                errors.append(f"Snapshot failed before reset: {exc}")
                cleanup_targets = None
        await self.db.factory_reset(delete_file=True)
        self.panels.clear()
        self._panel_filters.clear()
        self._home_view = None
        self._invalidate_role_cache()
        summary: dict[str, Any] = {
            "deleted_messages": 0,
            "deleted_threads": 0,
            "shop_message_deleted": False,
            "errors": errors,
        }
        if delete_discord_content and cleanup_targets:
            cleanup_summary = await self._purge_factory_reset_discord_content(cleanup_targets, guild)
            cleanup_summary.setdefault("errors", [])
            if errors:
                cleanup_summary["errors"] = errors + [err for err in cleanup_summary["errors"] if err]
            return cleanup_summary
        return summary

    async def _collect_factory_reset_cleanup_targets(self) -> dict[str, Any]:
        shop_channel_id = int(await self.db.get_shop_channel_id() or 0)
        shop_message_id = int(await self.db.get_shop_message_id() or 0)
        orders_channel_id = int(await self.db.get_orders_channel_id() or 0)
        order_refs_raw = await self.db.list_order_message_refs()
        order_refs: list[dict[str, int]] = []
        for ref in order_refs_raw:
            try:
                order_refs.append(
                    {
                        "order_id": int(ref.get("order_id") or 0),
                        "message_id": int(ref.get("message_id") or 0),
                        "thread_channel_id": int(ref.get("thread_channel_id") or 0),
                        "thread_message_id": int(ref.get("thread_message_id") or 0),
                    }
                )
            except Exception:
                continue
        receipt_threads = [int(t) for t in await self.db.list_receipt_thread_ids() if int(t)]
        return {
            "shop_channel_id": shop_channel_id,
            "shop_message_id": shop_message_id,
            "orders_channel_id": orders_channel_id,
            "order_messages": order_refs,
            "receipt_threads": receipt_threads,
        }

    async def _purge_factory_reset_discord_content(
        self,
        targets: dict[str, Any],
        guild: Optional[discord.Guild],
    ) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "deleted_messages": 0,
            "deleted_threads": 0,
            "shop_message_deleted": False,
            "errors": [],
        }
        channel_cache: dict[int, discord.abc.GuildChannel | None] = {}

        async def resolve(channel_id: int) -> Optional[discord.abc.GuildChannel]:
            if channel_id <= 0:
                return None
            if channel_id in channel_cache:
                return channel_cache[channel_id]
            channel = self.bot.get_channel(channel_id)
            if channel is not None:
                channel_cache[channel_id] = channel
                return channel
            if guild is not None:
                try:
                    channel = await guild.fetch_channel(channel_id)
                    channel_cache[channel_id] = channel
                    return channel
                except Exception:
                    pass
            for g in self.bot.guilds:
                if guild is not None and g.id == guild.id:
                    continue
                try:
                    channel = await g.fetch_channel(channel_id)
                    channel_cache[channel_id] = channel
                    return channel
                except Exception:
                    continue
            channel_cache[channel_id] = None
            return None

        shop_channel_id = int(targets.get("shop_channel_id") or 0)
        shop_message_id = int(targets.get("shop_message_id") or 0)
        if shop_channel_id and shop_message_id:
            channel = await resolve(shop_channel_id)
            if isinstance(channel, (discord.TextChannel, discord.Thread)):
                try:
                    msg = await channel.fetch_message(shop_message_id)
                    await msg.delete()
                    summary["deleted_messages"] += 1
                    summary["shop_message_deleted"] = True
                except discord.NotFound:
                    pass
                except discord.Forbidden as exc:
                    summary["errors"].append(f"Missing permission to delete shop message {shop_message_id}: {exc}")
                except Exception as exc:
                    summary["errors"].append(f"Failed to delete shop message {shop_message_id}: {exc}")
            else:
                summary["errors"].append(
                    f"Shop channel {shop_channel_id} not found; delete the pinned message manually."
                )

        orders_channel_id = int(targets.get("orders_channel_id") or 0)
        orders_channel = await resolve(orders_channel_id) if orders_channel_id else None
        order_refs = targets.get("order_messages") or []
        if order_refs and orders_channel is None and orders_channel_id:
            summary["errors"].append(
                f"Orders channel {orders_channel_id} not found; order tickets may remain."
            )
        if isinstance(orders_channel, (discord.TextChannel, discord.Thread)):
            for ref in order_refs:
                message_id = int(ref.get("message_id") or 0)
                if not message_id:
                    continue
                try:
                    msg = await orders_channel.fetch_message(message_id)
                    await msg.delete()
                    summary["deleted_messages"] += 1
                except discord.NotFound:
                    continue
                except discord.Forbidden as exc:
                    summary["errors"].append(
                        f"Missing permission to delete order message {message_id}: {exc}"
                    )
                except Exception as exc:
                    summary["errors"].append(f"Failed to delete order message {message_id}: {exc}")

        thread_ids: set[int] = set()
        for ref in order_refs:
            tid = int(ref.get("thread_channel_id") or 0)
            if tid > 0:
                thread_ids.add(tid)
        for tid in targets.get("receipt_threads", []):
            tid = int(tid)
            if tid > 0:
                thread_ids.add(tid)
        for thread_id in thread_ids:
            channel = await resolve(thread_id)
            if isinstance(channel, discord.Thread):
                try:
                    await channel.delete()
                    summary["deleted_threads"] += 1
                except discord.NotFound:
                    continue
                except discord.Forbidden as exc:
                    summary["errors"].append(
                        f"Missing permission to delete thread {thread_id}: {exc}"
                    )
                except Exception as exc:
                    summary["errors"].append(f"Failed to delete thread {thread_id}: {exc}")
        return summary

    async def _admin_snapshot(self, guild: Optional[discord.Guild]) -> dict[str, Any]:
        shop_channel_id = await self.db.get_shop_channel_id()
        orders_channel_id = await self.db.get_orders_channel_id()
        shopkeeper_roles = await self.db.get_shopkeeper_role_ids()
        admin_roles = await self.db.get_admin_role_ids()
        schedule = await self.db.get_weekly_reset_schedule()
        next_ts = await self.db.get_weekly_reset_next()
        last_reset = await self.db.get_setting_int("weekly_reset_last")

        def format_channel(cid: int) -> str:
            if not cid:
                return "Not set"
            if guild:
                ch = guild.get_channel(cid)
                if isinstance(ch, discord.TextChannel):
                    return ch.mention
            return f"`{cid}`"

        def format_roles(role_ids: list[int]) -> str:
            if not role_ids:
                return "Not set"
            mentions = []
            for rid in role_ids:
                if guild:
                    role = guild.get_role(rid)
                    if role:
                        mentions.append(role.mention)
                        continue
                mentions.append(f"`@{rid}`")
            return ", ".join(mentions)

        schedule_display = "Not configured"
        next_display = "-"
        if schedule:
            weekday = WEEKDAY_NAMES[schedule["weekday"] % 7]
            schedule_display = f"{weekday} {schedule['hour']:02d}:{schedule['minute']:02d} UTC"
            if next_ts:
                try:
                    next_dt = datetime.fromtimestamp(next_ts, tz=timezone.utc)
                    next_display = next_dt.strftime("%Y-%m-%d %H:%M UTC")
                except Exception:
                    next_display = "-"
        last_display = "-"
        if last_reset:
            try:
                last_dt = datetime.fromtimestamp(last_reset, tz=timezone.utc)
                last_display = last_dt.strftime("%Y-%m-%d %H:%M UTC")
            except Exception:
                last_display = "-"

        return {
            "shop_channel_id": shop_channel_id,
            "orders_channel_id": orders_channel_id,
            "shopkeeper_roles": shopkeeper_roles,
            "admin_roles": admin_roles,
            "shop_channel": format_channel(shop_channel_id),
            "orders_channel": format_channel(orders_channel_id),
            "shopkeeper_roles_display": format_roles(shopkeeper_roles),
            "admin_roles_display": format_roles(admin_roles),
            "weekly_schedule": schedule_display,
            "weekly_next": next_display,
            "weekly_last": last_display,
        }

    async def build_admin_home_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        snapshot = await self._admin_snapshot(guild)
        embed = discord.Embed(
            title="Admin Control Panel",
            description="Use the buttons below to configure the shop and database settings.",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Shop Window Channel", value=snapshot["shop_channel"], inline=True)
        embed.add_field(name="Orders Channel", value=snapshot["orders_channel"], inline=True)
        embed.add_field(name="Shopkeeper Roles", value=snapshot["shopkeeper_roles_display"], inline=False)
        embed.add_field(name="Admin Roles", value=snapshot["admin_roles_display"], inline=False)
        embed.add_field(
            name="Weekly Reset",
            value=f"{snapshot['weekly_schedule']}\nNext: {snapshot['weekly_next']}\nLast: {snapshot['weekly_last']}",
            inline=False,
        )
        return embed

    async def build_admin_setup_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        snapshot = await self._admin_snapshot(guild)
        embed = discord.Embed(
            title="Setup",
            description="Select the channels and roles used by the commissary.",
            color=discord.Color.dark_blue(),
        )
        embed.add_field(name="Shop Window Channel", value=snapshot["shop_channel"], inline=False)
        embed.add_field(name="Orders Channel", value=snapshot["orders_channel"], inline=False)
        embed.add_field(name="Shopkeeper Roles", value=snapshot["shopkeeper_roles_display"], inline=False)
        embed.add_field(name="Admin Roles", value=snapshot["admin_roles_display"], inline=False)
        return embed

    async def build_admin_database_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        snapshot = await self._admin_snapshot(guild)
        embed = discord.Embed(
            title="Database Maintenance",
            description="Manage weekly resets, sync inventory, and maintenance tasks.",
            color=discord.Color.dark_teal(),
        )
        embed.add_field(
            name="Weekly Reset Schedule",
            value=f"{snapshot['weekly_schedule']}\nNext: {snapshot['weekly_next']}\nLast: {snapshot['weekly_last']}",
            inline=False,
        )
        embed.add_field(
            name="Sync Storefront",
            value="Use this to pull the latest items from Google Sheets into the bot.",
            inline=False,
        )
        embed.add_field(
            name="Factory Reset",
            value="Clears all data and settings. Use with caution.",
            inline=False,
        )
        return embed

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
        user_id = int(user.id)
        active_char = await self.db.get_active_character(user_id)
        chars = await self.db.list_characters(user_id)
        cart_info = await self.db.get_cart(user_id)
        lines = cart_info.get("lines", [])
        embed = discord.Embed(
            title="Stonewall Commisary",
            description="Select a category to browse items, then choose an item to add to your cart.",
            color=discord.Color.blurple(),
        )

        categories: dict[str, list[dict[str, Any]]] = {}
        for it in items:
            raw_category = (it.get("category") or "").strip()
            category_name = raw_category or "Uncategorized"
            bucket = categories.setdefault(category_name, [])
            bucket.append(it)
        for bucket in categories.values():
            bucket.sort(key=lambda row: row.get("name", "").casefold())
        sorted_categories = sorted(categories.keys(), key=lambda name: name.casefold())

        selected_category = self._panel_filters.get(user_id, {}).get("category")
        if selected_category and selected_category not in categories:
            self._panel_filters.pop(user_id, None)
            selected_category = None
        effective_category = selected_category
        if not effective_category and len(sorted_categories) == 1:
            effective_category = sorted_categories[0]

        if effective_category:
            count = len(categories.get(effective_category, []))
            suffix = "item" if count == 1 else "items"
            embed.add_field(
                name="Browsing",
                value=f"{effective_category} ({count} {suffix})",
                inline=False,
            )
        elif items:
            embed.add_field(
                name="Browsing",
                value="Choose a category to view items.",
                inline=False,
            )
        else:
            embed.add_field(
                name="Browsing",
                value="No items available right now.",
                inline=False,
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

        # Category selector to filter items
        if sorted_categories:
            ordered_categories = sorted_categories
            if effective_category and effective_category in sorted_categories:
                ordered_categories = [effective_category] + [
                    name for name in sorted_categories if name != effective_category
                ]
            ordered_categories = ordered_categories[:MAX_OPTIONS]
            category_options: list[discord.SelectOption] = []
            category_map: dict[str, str] = {}
            for idx, name in enumerate(ordered_categories):
                count = len(categories.get(name, []))
                suffix = "item" if count == 1 else "items"
                label = f"{name} ({count} {suffix})"[:100]
                value = f"cat_{idx}"
                option = discord.SelectOption(label=label, value=value, default=name == effective_category)
                category_options.append(option)
                category_map[value] = name
            placeholder = effective_category or (ordered_categories[0] if len(ordered_categories) == 1 else "Choose a category")
            category_select = discord.ui.Select(
                placeholder=placeholder[:100],
                options=category_options,
                row=1,
                min_values=1,
                max_values=1,
            )
            async def on_pick_category(i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                raw_value = category_select.values[0]
                chosen = category_map.get(raw_value)
                uid = int(i.user.id)
                if chosen:
                    self._panel_filters[uid] = {"category": chosen}
                else:
                    self._panel_filters.pop(uid, None)
                embed2, view2 = await self._render_panel(i.user)
                await self._edit_panel(i, embed2, view2)

            category_select.callback = on_pick_category
            view.add_item(category_select)

        filtered_items: list[dict[str, Any]] = []
        if effective_category:
            filtered_items = categories.get(effective_category, [])
        elif not sorted_categories:
            filtered_items = items

        if filtered_items:
            options = []
            for it in filtered_items[:MAX_OPTIONS]:
                description = f"{self.sheet.format_cp(int(it['price_cp']))} | Weekly max {int(it.get('weekly_max',0))}"
                options.append(
                    discord.SelectOption(
                        label=it["name"][:100],
                        value=it["item_id"],
                        description=description[:100],
                    )
                )
            placeholder = "Choose an item"
            if effective_category:
                placeholder = f"Choose item ({effective_category})"
            select = discord.ui.Select(placeholder=placeholder[:100], options=options, row=2)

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
                            pending = await self.cog.db.user_item_pending_qty(
                                mi.user.id, item["item_id"]
                            )
                            weekly = await self.cog.db.get_weekly_total(
                                mi.user.id, item["item_id"]
                            )
                            if weekly + pending + qty > max_qty:
                                await mi.followup.send(
                                    f"Weekly limit for {item['name']} is {max_qty}. You have {pending} pending and {weekly} fulfilled this week.",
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
        else:
            placeholder = "No items available"
            if items and sorted_categories:
                placeholder = "Choose a category first"
            empty_label = "No items available"
            if items and sorted_categories:
                empty_label = "Select a category"
            empty_select = discord.ui.Select(
                placeholder=placeholder[:100],
                options=[discord.SelectOption(label=empty_label, value="none")],
                row=2,
                disabled=True,
            )
            view.add_item(empty_select)

        # (inline per-line cart controls removed)

        # Row 3: navigation buttons to subviews
        btn_manage_cart = discord.ui.Button(label="Manage Cart", style=discord.ButtonStyle.primary, custom_id="manage_cart", row=3)
        btn_manage_chars = discord.ui.Button(label="Add / Manage Characters", style=discord.ButtonStyle.secondary, custom_id="manage_chars", row=3)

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
        row = 4
        btn_presets = discord.ui.Button(
            label="Order Presets", style=discord.ButtonStyle.secondary, custom_id="cart_presets", row=row
        )
        btn_order = discord.ui.Button(
            label="Order Items",
            style=discord.ButtonStyle.success,
            custom_id="cart_order",
            row=row,
            disabled=not lines,
        )

        # Normalize action button labels
        btn_presets.label = f"{EMOJI_PRESET} Order Presets"
        btn_order.label = "\u2705 Order Items"
        async def on_presets(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            embed2, view2 = await self._render_presets(i.user)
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
        btn_presets.callback = on_presets
        btn_order.callback = on_order
        view.add_item(btn_presets)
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
            btn_edit = discord.ui.Button(label="Edit Qty", style=discord.ButtonStyle.primary, row=1)
            btn_remove = discord.ui.Button(label="Remove Line", style=discord.ButtonStyle.danger, row=1)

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
                        self.qty = discord.ui.TextInput(
                            label=f"New qty for {line['name']}",
                            placeholder=str(line['qty']),
                            max_length=4,
                        )
                        self.add_item(self.qty)

                    async def on_submit(self, mi: discord.Interaction):
                        await mi.response.defer(ephemeral=True)
                        try:
                            new_qty = int(float(self.qty.value))
                        except Exception:
                            return await mi.followup.send("Quantity must be a number.", ephemeral=True)
                        if new_qty < 0:
                            return await mi.followup.send("Quantity cannot be negative.", ephemeral=True)
                        requested_qty = new_qty

                        # Weekly max enforcement
                        item = await self.cog.db.get_item_by_id(line["item_id"])
                        max_qty = int(item.get("weekly_max") or 0) if item else 0
                        warning_message: Optional[str] = None
                        if max_qty > 0 and new_qty > 0:
                            pending = await self.cog.db.user_item_pending_qty(mi.user.id, line["item_id"])
                            weekly = await self.cog.db.get_weekly_total(mi.user.id, line["item_id"])
                            current = int(line["qty"])
                            available = max_qty - (weekly + pending - current)
                            if available <= 0:
                                return await mi.followup.send(
                                    f"Weekly limit for {line['name']} is {max_qty}. You have {pending} pending and {weekly} fulfilled this week, so nothing more can be added right now.",
                                    ephemeral=True,
                                )
                            if new_qty > available:
                                new_qty = available
                                warning_message = (
                                    f"Weekly limit for {line['name']} is {max_qty}. You have {pending} pending and {weekly} fulfilled this week. Set quantity to {new_qty} (requested {requested_qty})."
                                )
                        await self.cog.db.update_cart_qty(mi.user.id, line_id, new_qty)
                        embed2, view2 = await self.cog._render_manage_cart(mi.user)
                        await self.cog._edit_panel(mi, embed2, view2)
                        if warning_message:
                            await mi.followup.send(warning_message, ephemeral=True)
                            return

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

        btn_clear = discord.ui.Button(label="Clear Cart", style=discord.ButtonStyle.secondary, row=2)
        btn_clear.label = "\U0001F9F9 Clear Cart"
        btn_clear.disabled = not bool(lines)

        async def on_clear(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            await self.db.clear_cart(i.user.id)
            embed2, view2 = await self._render_manage_cart(i.user)
            await self._edit_panel(i, embed2, view2)

        btn_clear.callback = on_clear
        view.add_item(btn_clear)

        btn_back = discord.ui.Button(label="Back to Shop", style=discord.ButtonStyle.secondary, row=4)

        async def on_back(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            embed2, view2 = await self._render_panel(i.user)
            await self._edit_panel(i, embed2, view2)

        btn_back.callback = on_back
        view.add_item(btn_back)
        return embed, view
    async def _render_presets(self, user: discord.abc.User) -> tuple[discord.Embed, discord.ui.View]:
        user_id = user.id
        presets = await self.db.list_cart_presets(user_id)
        cart_info = await self.db.get_cart(user_id)
        cart_lines = cart_info.get("lines", [])
        cart_has_lines = bool(cart_lines)
        active_char = await self.db.get_active_character(user_id)

        filters = self._panel_filters.setdefault(user_id, {})
        selected_id: Optional[int] = None
        if presets:
            stored = filters.get("preset_id")
            for preset in presets:
                if stored and str(preset["preset_id"]) == stored:
                    selected_id = int(preset["preset_id"])
                    break
            if selected_id is None:
                selected_id = int(presets[0]["preset_id"])
                filters["preset_id"] = str(selected_id)
        else:
            filters.pop("preset_id", None)

        selected_preset = None
        if selected_id is not None:
            selected_preset = await self.db.get_cart_preset(user_id, selected_id)
            if not selected_preset:
                filters.pop("preset_id", None)
                selected_preset = None
                selected_id = None

        embed = discord.Embed(
            title="Order Presets",
            description="Save frequently used carts and load them in a tap.",
            color=discord.Color.blurple(),
        )
        if selected_preset:
            character_name = selected_preset.get("character_name") or ""
            summary = character_name or "(no character)"
            lines_preview = self._format_line_items(selected_preset.get("lines", [])[:MAX_OPTIONS])
            embed.add_field(
                name=f"Selected: {selected_preset['name']} -> {summary}",
                value=lines_preview or "*(empty)*",
                inline=False,
            )
            if selected_preset.get("lines") and len(selected_preset["lines"]) > MAX_OPTIONS:
                embed.add_field(
                    name="Truncated",
                    value=f"Showing first {MAX_OPTIONS} items.",
                    inline=False,
                )
        elif presets:
            names = "\n".join(f"- {row['name']}" for row in presets[:MAX_OPTIONS])
            embed.add_field(name="Saved presets", value=names, inline=False)
        else:
            embed.add_field(
                name="No presets yet",
                value="Use **Save Current Cart** to capture your first preset.",
                inline=False,
            )

        view = discord.ui.View(timeout=300)
        if presets:
            options: list[discord.SelectOption] = []
            for preset in presets[:MAX_OPTIONS]:
                label = preset["name"][:100]
                description = (preset.get("character_name") or "No character")[:100]
                option = discord.SelectOption(
                    label=label,
                    value=str(preset["preset_id"]),
                    description=description if description else None,
                    default=selected_id is not None and preset["preset_id"] == selected_id,
                )
                options.append(option)
            preset_select = discord.ui.Select(
                placeholder="Choose a preset",
                options=options,
                row=0,
            )

            async def on_select(i: discord.Interaction):
                self._panel_filters.setdefault(i.user.id, {})["preset_id"] = preset_select.values[0]
                embed2, view2 = await self._render_presets(i.user)
                await self._edit_panel(i, embed2, view2)

            preset_select.callback = on_select
            view.add_item(preset_select)
        else:
            empty_select = discord.ui.Select(
                placeholder="No presets saved yet",
                options=[discord.SelectOption(label="No presets available", value="none")],
                row=0,
                disabled=True,
            )
            view.add_item(empty_select)

        class PresetDetailsModal(discord.ui.Modal, title="Preset Details"):
            def __init__(self, cog: "ShopCog", preset: dict[str, Any]):
                super().__init__(timeout=300)
                self.cog = cog
                self.preset_id = int(preset["preset_id"])
                self.name = discord.ui.TextInput(
                    label="Preset name",
                    default=str(preset["name"]),
                    max_length=80,
                )
                self.character = discord.ui.TextInput(
                    label="Character name",
                    default=str(preset.get("character_name") or ""),
                    required=False,
                    max_length=12,
                )
                self.add_item(self.name)
                self.add_item(self.character)

            async def on_submit(self, mi: discord.Interaction):
                await mi.response.defer(ephemeral=True)
                try:
                    await self.cog.db.rename_cart_preset(
                        mi.user.id,
                        self.preset_id,
                        self.name.value,
                        self.character.value,
                    )
                except ValueError as exc:
                    await mi.followup.send(str(exc), ephemeral=True)
                    return
                filters = self.cog._panel_filters.setdefault(mi.user.id, {})
                filters["preset_id"] = str(self.preset_id)
                embed2, view2 = await self.cog._render_presets(mi.user)
                await self.cog._edit_panel(mi, embed2, view2)
                await mi.followup.send("Preset updated.", ephemeral=True)

        btn_load = discord.ui.Button(
            label="Load to Cart",
            style=discord.ButtonStyle.primary,
            row=1,
            disabled=selected_id is None,
        )

        async def on_load(i: discord.Interaction):
            if selected_id is None:
                return await i.response.send_message("Select a preset first.", ephemeral=True)
            await i.response.defer(ephemeral=True)
            preset = await self.db.get_cart_preset(i.user.id, selected_id)
            if not preset:
                if filters.get("preset_id") == str(selected_id):
                    filters.pop("preset_id", None)
                embed2, view2 = await self._render_presets(i.user)
                await self._edit_panel(i, embed2, view2)
                await i.followup.send("Preset not found.", ephemeral=True)
                return

            preset_lines = list(preset.get("lines", []) or [])
            if not preset_lines:
                await i.followup.send("Preset is empty.", ephemeral=True)
                return

            await self.db.clear_cart(i.user.id)

            adjustments: list[str] = []
            added_any = False

            for line in preset_lines:
                item_id = str(line.get("item_id") or "")
                name = str(line.get("name") or "(unnamed)")
                try:
                    requested_qty = int(line.get("qty") or 0)
                except Exception:
                    requested_qty = 0
                if not item_id or requested_qty <= 0:
                    continue
                try:
                    price_cp = int(line.get("price_cp") or 0)
                except Exception:
                    price_cp = 0
                purpose = str(line.get("purpose") or "")

                allowed_qty = requested_qty
                item = await self.db.get_item_by_id(item_id)
                max_qty = int(item.get("weekly_max") or 0) if item else 0
                if max_qty > 0:
                    pending = await self.db.user_item_pending_qty(i.user.id, item_id)
                    weekly = await self.db.get_weekly_total(i.user.id, item_id)
                    available = max_qty - (pending + weekly)
                    if available <= 0:
                        adjustments.append(f"{name}: weekly max {max_qty} reached; skipped.")
                        continue
                    if allowed_qty > available:
                        allowed_qty = available
                        adjustments.append(f"{name}: added {allowed_qty} of {requested_qty} (weekly max {max_qty}).")

                if allowed_qty <= 0:
                    continue

                await self.db.add_to_cart(
                    i.user.id,
                    item_id,
                    name,
                    allowed_qty,
                    price_cp,
                    purpose=purpose,
                )
                added_any = True
                if not item:
                    adjustments.append(f"{name}: item not found in store; added without weekly cap.")

            character_name = preset.get("character_name") or ""
            if character_name:
                try:
                    await self.db.set_active_character(i.user.id, character_name)
                except ValueError:
                    pass

            embed2, view2 = await self._render_panel(i.user)
            await self._edit_panel(i, embed2, view2)

            message = f"Loaded preset '{preset['name']}' into your cart."
            if character_name:
                message += f" Active character set to {character_name}."
            if not added_any:
                message += " No items were added (weekly limits already reached)."
            if adjustments:
                shown = adjustments[:4]
                message += "\n" + "\n".join(shown)
                remaining = len(adjustments) - len(shown)
                if remaining > 0:
                    message += f"\n(+{remaining} more adjustments)"
            await i.followup.send(message, ephemeral=True)

        btn_load.callback = on_load
        view.add_item(btn_load)

        btn_update = discord.ui.Button(
            label="Update from Cart",
            style=discord.ButtonStyle.secondary,
            row=1,
            disabled=selected_id is None or not cart_has_lines,
        )

        async def on_update(i: discord.Interaction):
            if selected_id is None:
                return await i.response.send_message("Select a preset first.", ephemeral=True)
            await i.response.defer(ephemeral=True)
            snapshot = await self.db.get_cart(i.user.id)
            if not snapshot.get("lines"):
                await i.followup.send("Your cart is empty.", ephemeral=True)
                return
            try:
                await self.db.update_cart_preset_from_cart(i.user.id, selected_id)
            except ValueError as exc:
                await i.followup.send(str(exc), ephemeral=True)
                return
            embed2, view2 = await self._render_presets(i.user)
            await self._edit_panel(i, embed2, view2)
            await i.followup.send("Preset updated from your cart.", ephemeral=True)

        btn_update.callback = on_update
        view.add_item(btn_update)

        btn_edit = discord.ui.Button(
            label="Rename / Character",
            style=discord.ButtonStyle.secondary,
            row=2,
            disabled=selected_id is None,
        )

        async def on_edit_details(i: discord.Interaction):
            if selected_preset is None:
                return await i.response.send_message("Select a preset first.", ephemeral=True)
            await i.response.send_modal(PresetDetailsModal(self, selected_preset))

        btn_edit.callback = on_edit_details
        view.add_item(btn_edit)

        btn_delete = discord.ui.Button(
            label="Delete Preset",
            style=discord.ButtonStyle.danger,
            row=2,
            disabled=selected_id is None,
        )

        async def on_delete(i: discord.Interaction):
            if selected_id is None:
                return await i.response.send_message("Select a preset first.", ephemeral=True)
            await i.response.defer(ephemeral=True)
            await self.db.delete_cart_preset(i.user.id, selected_id)
            if filters.get("preset_id") == str(selected_id):
                filters.pop("preset_id", None)
            embed2, view2 = await self._render_presets(i.user)
            await self._edit_panel(i, embed2, view2)
            await i.followup.send("Preset deleted.", ephemeral=True)

        btn_delete.callback = on_delete
        view.add_item(btn_delete)

        btn_save = discord.ui.Button(
            label="Save Current Cart",
            style=discord.ButtonStyle.success,
            row=3,
            disabled=not cart_has_lines,
        )

        async def on_save(i: discord.Interaction):
            if not cart_has_lines:
                return await i.response.send_message("Your cart is empty.", ephemeral=True)
            await i.response.send_modal(SavePresetModal(self, default_character=str(active_char or "")))

        btn_save.callback = on_save
        view.add_item(btn_save)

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

    @app_commands.command(name="shop_admin", description="Open the commissary admin panel.")
    async def shop_admin(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("This command can only be used inside a server.", ephemeral=True)
        if not await self.is_admin_member(interaction.user):
            return await interaction.response.send_message("You need an admin role to open this panel.", ephemeral=True)
        view = AdminHomeView(self, interaction.user.id)
        embed = await view.build_embed(interaction.guild)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        try:
            message = await interaction.original_response()
            view.message_id = message.id
        except Exception:
            pass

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
    cog.start_background_tasks()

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
# ---------- admin views ----------

class BaseAdminView(discord.ui.View):
    def __init__(self, cog: "ShopCog", user_id: int, *, timeout: float | None = 300):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.user_id = user_id
        self.message_id: int | None = None

    def attach(self, message_id: int) -> "BaseAdminView":
        self.message_id = message_id
        return self

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.message_id is None and interaction.message:
            self.message_id = interaction.message.id
        if int(interaction.user.id) != self.user_id:
            await interaction.response.send_message("This admin panel belongs to someone else.", ephemeral=True)
            return False
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("This panel can only be used inside the server.", ephemeral=True)
            return False
        if not await self.cog.is_admin_member(interaction.user):
            await interaction.response.send_message("You need an admin role to do that.", ephemeral=True)
            return False
        return True

    async def build_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        raise NotImplementedError

    async def update_message(
        self,
        interaction: discord.Interaction,
        *,
        embed: Optional[discord.Embed] = None,
        view: Optional["BaseAdminView"] = None,
    ) -> None:
        target_view = view or self
        if isinstance(target_view, BaseAdminView):
            target_view.message_id = self.message_id
            embed = embed or await target_view.build_embed(interaction.guild)
        else:
            embed = embed or await self.build_embed(interaction.guild)
        if interaction.response.is_done():
            await interaction.followup.edit_message(message_id=self.message_id, embed=embed, view=target_view)
        else:
            await interaction.response.edit_message(embed=embed, view=target_view)

    async def notify_and_refresh(self, interaction: discord.Interaction, message: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=False)
        await self.update_message(interaction)
        if message:
            await interaction.followup.send(message, ephemeral=True)

    async def transition(self, interaction: discord.Interaction, view: "BaseAdminView") -> None:
        view.message_id = self.message_id
        await interaction.response.defer(ephemeral=True, thinking=False)
        embed = await view.build_embed(interaction.guild)
        await interaction.followup.edit_message(message_id=self.message_id, embed=embed, view=view)


class AdminHomeView(BaseAdminView):
    async def build_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        return await self.cog.build_admin_home_embed(guild)

    @discord.ui.button(label="Setup", style=discord.ButtonStyle.primary)
    async def open_setup(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.transition(interaction, AdminSetupView(self.cog, self.user_id).attach(self.message_id))

    @discord.ui.button(label="Configure Database", style=discord.ButtonStyle.secondary)
    async def open_database(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.transition(interaction, AdminDatabaseView(self.cog, self.user_id).attach(self.message_id))


class AdminSetupView(BaseAdminView):
    def __init__(self, cog: "ShopCog", user_id: int):
        super().__init__(cog, user_id)
        self.add_item(_ShopChannelSelect(self))
        self.add_item(_OrdersChannelSelect(self))
        self.add_item(_ShopkeeperRoleSelect(self))
        self.add_item(_AdminRoleSelect(self))

    async def build_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        return await self.cog.build_admin_setup_embed(guild)

    @discord.ui.button(label="Clear Shopkeeper Roles", style=discord.ButtonStyle.secondary, row=4)
    async def clear_shop_roles(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.cog.db.set_shopkeeper_role_ids([])
        self.cog._invalidate_role_cache("shopkeeper")
        await self.notify_and_refresh(interaction, "Shopkeeper roles cleared.")

    @discord.ui.button(label="Clear Admin Roles", style=discord.ButtonStyle.secondary, row=4)
    async def clear_admin_roles(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.cog.db.set_admin_role_ids([])
        self.cog._invalidate_role_cache("admin")
        await self.notify_and_refresh(
            interaction,
            "Admin roles cleared. Users with Manage Server can still open the panel.",
        )

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary, row=4)
    async def back(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.transition(interaction, AdminHomeView(self.cog, self.user_id).attach(self.message_id))


class AdminDatabaseView(BaseAdminView):
    async def build_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        return await self.cog.build_admin_database_embed(guild)

    @discord.ui.button(label="Set Weekly Reset", style=discord.ButtonStyle.primary)
    async def set_weekly_reset(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(WeeklyResetModal(self))

    @discord.ui.button(label="Clear Weekly Reset", style=discord.ButtonStyle.secondary)
    async def clear_weekly_reset(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.cog.db.clear_weekly_reset_schedule()
        await self.notify_and_refresh(interaction, "Weekly reset schedule cleared.")

    @discord.ui.button(label="Manual Reset Weeklies", style=discord.ButtonStyle.secondary, row=1)
    async def manual_reset(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=False)
        try:
            await self.cog.run_manual_weekly_reset()
            msg = f"{EMOJI_CHECK} Weekly totals reset."
        except Exception as exc:
            msg = f"Failed to reset weekly totals: {exc}"
        await self.update_message(interaction)
        await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(label="Sync Prices/Items", style=discord.ButtonStyle.primary, row=1)
    async def sync_prices(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=False)
        try:
            count = await self.cog.sync_storefront_from_sheets()
            msg = f"{EMOJI_CHECK} Synced {count} item(s) from Sheets."
        except Exception as exc:
            msg = f"Failed to sync storefront: {exc}"
        await self.update_message(interaction)
        await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(label="Factory Reset", style=discord.ButtonStyle.danger, row=2)
    async def factory_reset(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        options = FactoryResetOptions(self.cog, self.user_id, parent=self).attach(self.message_id)
        embed = await options.build_embed(interaction.guild)
        await interaction.response.edit_message(embed=embed, view=options)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary, row=4)
    async def back(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.transition(interaction, AdminHomeView(self.cog, self.user_id).attach(self.message_id))


class _ShopChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: AdminSetupView):
        super().__init__(
            channel_types=[discord.ChannelType.text],
            placeholder="Select shop window channel",
            min_values=1,
            max_values=1,
            row=0,
        )
        self.parent_view = view


    async def callback(self, interaction: discord.Interaction) -> None:
        value = self.values[0]
        channel_id = int(getattr(value, "id", value))
        await self.parent_view.cog.db.set_shop_channel_id(channel_id)
        try:
            await self.parent_view.cog.ensure_shop_home(interaction.guild)
        except Exception:
            pass
        mention = f"<#{channel_id}>"
        if interaction.guild:
            channel = interaction.guild.get_channel(channel_id)
            if isinstance(channel, discord.TextChannel):
                mention = channel.mention
        await self.parent_view.notify_and_refresh(interaction, f"Shop window channel set to {mention}.")


class _OrdersChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: AdminSetupView):
        super().__init__(
            channel_types=[discord.ChannelType.text],
            placeholder="Select orders channel",
            min_values=1,
            max_values=1,
            row=1,
        )
        self.parent_view = view

    async def callback(self, interaction: discord.Interaction) -> None:
        value = self.values[0]
        channel_id = int(getattr(value, "id", value))
        await self.parent_view.cog.db.set_orders_channel_id(channel_id)
        mention = f"<#{channel_id}>"
        if interaction.guild:
            channel = interaction.guild.get_channel(channel_id)
            if isinstance(channel, discord.TextChannel):
                mention = channel.mention
        await self.parent_view.notify_and_refresh(interaction, f"Orders channel set to {mention}.")


class _ShopkeeperRoleSelect(discord.ui.RoleSelect):
    def __init__(self, view: AdminSetupView):
        super().__init__(placeholder="Select shopkeeper roles", min_values=1, max_values=10, row=2)
        self.parent_view = view

    async def callback(self, interaction: discord.Interaction) -> None:
        roles = [role for role in self.values if isinstance(role, discord.Role)]
        await self.parent_view.cog.db.set_shopkeeper_role_ids([role.id for role in roles])
        self.parent_view.cog._invalidate_role_cache("shopkeeper")
        names = ", ".join(role.mention for role in roles) if roles else "Not set"
        await self.parent_view.notify_and_refresh(interaction, f"Shopkeeper roles updated: {names}.")


class _AdminRoleSelect(discord.ui.RoleSelect):
    def __init__(self, view: AdminSetupView):
        super().__init__(placeholder="Select admin roles", min_values=1, max_values=10, row=3)
        self.parent_view = view

    async def callback(self, interaction: discord.Interaction) -> None:
        roles = [role for role in self.values if isinstance(role, discord.Role)]
        await self.parent_view.cog.db.set_admin_role_ids([role.id for role in roles])
        self.parent_view.cog._invalidate_role_cache("admin")
        names = ", ".join(role.mention for role in roles) if roles else "Not set"
        await self.parent_view.notify_and_refresh(interaction, f"Admin roles updated: {names}.")


class WeeklyResetModal(discord.ui.Modal):
    def __init__(self, view: AdminDatabaseView):
        super().__init__(title="Set Weekly Reset")
        self.parent_view = view
        self.day = discord.ui.TextInput(label="Day of week", placeholder="Monday")
        self.time = discord.ui.TextInput(label="Time (HH:MM, 24h UTC)", placeholder="05:00")
        self.add_item(self.day)
        self.add_item(self.time)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        mapping = {name.lower(): idx for idx, name in enumerate(WEEKDAY_NAMES)}
        day_value = self.day.value.strip().lower()
        if day_value not in mapping:
            await interaction.response.send_message(
                "Invalid day of week. Use names like Monday, Tuesday, etc.",
                ephemeral=True,
            )
            return
        time_value = self.time.value.strip()
        try:
            hour_str, minute_str = time_value.split(":", 1)
            hour = int(hour_str)
            minute = int(minute_str)
        except Exception:
            await interaction.response.send_message(
                "Invalid time. Use HH:MM in 24-hour format (UTC).",
                ephemeral=True,
            )
            return
        if not (0 <= hour < 24 and 0 <= minute < 60):
            await interaction.response.send_message("Hour must be 0-23 and minute 0-59.", ephemeral=True)
            return
        weekday = mapping[day_value]
        await self.parent_view.cog.db.set_weekly_reset_schedule(weekday, hour, minute)
        next_dt = self.parent_view.cog._compute_next_reset(
            {"weekday": weekday, "hour": hour, "minute": minute},
            reference=datetime.now(timezone.utc),
        )
        await self.parent_view.cog.db.set_weekly_reset_next(int(next_dt.timestamp()))
        message = (
            f"Weekly reset scheduled for {WEEKDAY_NAMES[weekday]} {hour:02d}:{minute:02d} UTC. "
            f"Next reset at {next_dt.strftime('%Y-%m-%d %H:%M UTC')}"
        )
        await interaction.response.send_message(message, ephemeral=True)
        if self.parent_view.message_id is not None:
            embed = await self.parent_view.build_embed(interaction.guild)
            await interaction.followup.edit_message(message_id=self.parent_view.message_id, embed=embed, view=self.parent_view)



class FactoryResetOptions(BaseAdminView):
    def __init__(self, cog: "ShopCog", user_id: int, *, parent: "AdminDatabaseView"):
        super().__init__(cog, user_id, timeout=60)
        self.parent = parent

    async def build_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        return discord.Embed(
            title="Factory Reset",
            description=(
                "Choose whether the factory reset should also delete Stonewall Commisary order messages "
                "and receipt threads created by the bot before continuing."
            ),
            color=discord.Color.orange(),
        )

    @discord.ui.button(label="Delete messages & threads", style=discord.ButtonStyle.danger)
    async def delete_messages(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        confirm = FactoryResetConfirm(
            self.cog,
            self.user_id,
            parent=self.parent,
            delete_discord_content=True,
        ).attach(self.message_id)
        embed = await confirm.build_embed(interaction.guild)
        await interaction.response.edit_message(embed=embed, view=confirm)

    @discord.ui.button(label="Keep messages/threads", style=discord.ButtonStyle.secondary)
    async def keep_messages(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        confirm = FactoryResetConfirm(
            self.cog,
            self.user_id,
            parent=self.parent,
            delete_discord_content=False,
        ).attach(self.message_id)
        embed = await confirm.build_embed(interaction.guild)
        await interaction.response.edit_message(embed=embed, view=confirm)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=False)
        self.parent.message_id = self.message_id
        embed = await self.parent.build_embed(interaction.guild)
        await interaction.followup.edit_message(message_id=self.message_id, embed=embed, view=self.parent)
        await interaction.followup.send("Factory reset cancelled.", ephemeral=True)



class FactoryResetConfirm(BaseAdminView):
    def __init__(self, cog: "ShopCog", user_id: int, *, parent: "AdminDatabaseView", delete_discord_content: bool):
        super().__init__(cog, user_id, timeout=60)
        self.parent = parent
        self.delete_discord_content = delete_discord_content

    async def build_embed(self, guild: Optional[discord.Guild]) -> discord.Embed:
        cleanup_line = (
            "Discord cleanup: order messages and receipt threads created by the bot will be deleted."
            if self.delete_discord_content
            else "Discord cleanup: existing order messages and receipt threads will be kept."
        )
        return discord.Embed(
            title="Confirm Factory Reset",
            description=(
                "This will delete all items, carts, orders, characters, and settings stored by the bot.\n"
                f"{cleanup_line}\n"
                "This cannot be undone."
            ),
            color=discord.Color.red(),
        )

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=False)
        try:
            result = await self.cog.factory_reset_database(
                delete_discord_content=self.delete_discord_content,
                guild=interaction.guild,
            )
            msg_lines = ["Factory reset complete."]
            if self.delete_discord_content:
                removed_bits: list[str] = []
                removed_messages = int(result.get("deleted_messages") or 0)
                removed_threads = int(result.get("deleted_threads") or 0)
                if removed_messages:
                    removed_bits.append(f"{removed_messages} message(s)")
                if removed_threads:
                    removed_bits.append(f"{removed_threads} thread(s)")
                if removed_bits:
                    msg_lines.append("Removed " + ", ".join(removed_bits) + ".")
                else:
                    msg_lines.append("No Discord messages or threads were removed.")
                if result.get("shop_message_deleted"):
                    msg_lines.append("The shop panel message will be recreated automatically when needed.")
            errors = [err for err in (result.get("errors") or []) if err]
            if errors:
                msg_lines.append("Issues:")
                max_errors = 3
                for err in errors[:max_errors]:
                    msg_lines.append(f"- {err}")
                remaining = len(errors) - max_errors
                if remaining > 0:
                    msg_lines.append(f"...and {remaining} more issue(s).")
            msg = "\n".join(msg_lines)
        except Exception as exc:
            msg = f"Factory reset failed: {exc}"
        self.parent.message_id = self.message_id
        embed = await self.parent.build_embed(interaction.guild)
        await interaction.followup.edit_message(message_id=self.message_id, embed=embed, view=self.parent)
        await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=False)
        self.parent.message_id = self.message_id
        embed = await self.parent.build_embed(interaction.guild)
        await interaction.followup.edit_message(message_id=self.message_id, embed=embed, view=self.parent)
        await interaction.followup.send("Factory reset cancelled.", ephemeral=True)







