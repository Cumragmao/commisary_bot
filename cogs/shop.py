# cogs/shop.py

import os
import asyncio
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands

from sheets.manager import SheetManager
from utils.db import DB

SHEET_NAME = os.getenv("GOOGLE_SHEET_NAME", "Stonewall_Commisary")
SHOPKEEPER_ROLE_ID = int(os.getenv("SHOPKEEPER_ROLE_ID", "0"))
ORDERS_CHANNEL_ID = int(os.getenv("ORDERS_CHANNEL_ID", "0"))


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
            emb.add_field(name="Status", value=f"Fulfilled by {i.user} at {ts}", inline=False)
            await i.message.edit(embed=emb, view=None)
        except Exception:
            pass
        await i.followup.send("✅ Fulfilled. Logged to Sheets and stock updated.", ephemeral=True)

    @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel", custom_id="order_cancel")
    async def cancel(self, i: discord.Interaction, button: discord.ui.Button):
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
            status="Cancelled",
            assigned_to=str(i.user),
            decrement_stock=False,
        )

        await self.cog.db.close_order(order_id, "cancelled")
        # Edit the ticket embed and remove buttons so it can't be double-processed
        try:
            emb = i.message.embeds[0] if i.message.embeds else discord.Embed(title="Order")
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            emb.add_field(name="Status", value=f"Cancelled by {i.user} at {ts}", inline=False)
            await i.message.edit(embed=emb, view=None)
        except Exception:
            pass
        await i.followup.send("🛑 Cancelled. Logged to Sheets.", ephemeral=True)


class ShopCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        creds = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.sheet = SheetManager(SHEET_NAME, credentials_file=creds)
        self.db = DB(path=os.getenv("DB_PATH", "data/commisary.db"))
        self.panels: dict[int, int] = {}  # user_id -> ephemeral panel message_id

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

    # ---------- panel utilities ----------
    async def _ensure_panel(self, interaction: discord.Interaction) -> int:
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            return msg_id
        msg = await interaction.followup.send("Loading shop…", ephemeral=True)
        self.panels[interaction.user.id] = msg.id
        return msg.id

    async def _edit_panel(
        self, interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View
    ):
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            try:
                await interaction.followup.edit_message(
                    message_id=msg_id, embed=embed, view=view
                )
                return
            except discord.NotFound:
                pass
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        self.panels[interaction.user.id] = msg.id

    async def _render_panel(self, user: discord.abc.User) -> tuple[discord.Embed, discord.ui.View]:
        items = await self.db.get_storefront()
        active_char = await self.db.get_active_character(user.id)
        chars = await self.db.list_characters(user.id)
        cart_info = await self.db.get_cart(user.id)
        lines = cart_info.get("lines", [])

        embed = discord.Embed(
            title="🛒 Stonewall Commisary",
            description="Select an item to add to your cart.",
            color=discord.Color.blurple(),
        )

        if lines:
            cart_desc = "\n".join(
                f"• **{ln['name']}** x{ln['qty']} — {self.sheet.format_cp(int(ln['price_cp']))} each"
                for ln in lines
            )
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
                for name in chars[:25]
            ]
            ph = active_char or "Choose Character"
            char_select = discord.ui.Select(placeholder=ph, options=char_options, row=0)

            async def on_pick_char(i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                await self.db.set_active_character(i.user.id, char_select.values[0])
                embed2, view2 = await self._render_panel(i.user)
                await self._edit_panel(i, embed2, view2)

            char_select.callback = on_pick_char
            view.add_item(char_select)

        if items:
            options = []
            for it in items[:25]:
                options.append(
                    discord.SelectOption(
                        label=it["name"][:100],
                        value=it["item_id"],
                        description=
                        f"{self.sheet.format_cp(int(it['price_cp']))} — Weekly max {int(it.get('weekly_max',0))}"[:100],
                    )
                )
            select = discord.ui.Select(placeholder="Choose an item", options=options, row=1)

            async def on_pick(i: discord.Interaction):
                item_id = select.values[0]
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
                        self.purpose = discord.ui.TextInput(
                            label="Purpose (optional)",
                            style=discord.TextStyle.paragraph,
                            required=False,
                        )
                        self.add_item(self.qty)
                        self.add_item(self.purpose)

                    async def on_submit(self, mi: discord.Interaction):
                        await mi.response.defer(ephemeral=True)
                        try:
                            qty = int(float(self.qty.value))
                            if qty <= 0:
                                return await mi.followup.send(
                                    "Quantity must be a positive number.", ephemeral=True
                                )
                        except Exception:
                            return await mi.followup.send(
                                "Quantity must be a number.", ephemeral=True
                            )

                        max_qty = int(item.get("weekly_max") or 0)
                        if max_qty > 0:
                            pending = await self.cog.db.user_item_pending_qty(
                                mi.user.id, item["item_id"]
                            )
                            if pending + qty > max_qty:
                                return await mi.followup.send(
                                    f"Weekly limit for {item['name']} is {max_qty}. You have {pending} pending.",
                                    ephemeral=True,
                                )

                        await self.cog.db.add_to_cart(
                            mi.user.id,
                            item["item_id"],
                            item["name"],
                            qty,
                            int(item["price_cp"]),
                            purpose=str(self.purpose.value or ""),
                        )

                        embed2, view2 = await self.cog._render_panel(mi.user)
                        await self.cog._edit_panel(mi, embed2, view2)

                await i.response.send_modal(QuantityModal(self, item))

            select.callback = on_pick
            view.add_item(select)

        for idx, ln in enumerate([]):
            row = idx + 2
            btn_plus = discord.ui.Button(
                label="+", style=discord.ButtonStyle.primary, custom_id=f"cart_inc:{ln['id']}", row=row
            )
            btn_minus = discord.ui.Button(
                label="-", style=discord.ButtonStyle.secondary, custom_id=f"cart_dec:{ln['id']}", row=row
            )
            btn_del = discord.ui.Button(
                emoji="🗑", style=discord.ButtonStyle.danger, custom_id=f"cart_del:{ln['id']}", row=row
            )

            def make_cb(kind: str, line_id: int):
                async def cb(i: discord.Interaction):
                    await i.response.defer(ephemeral=True)
                    cart_now = await self.db.get_cart(i.user.id)
                    line = next((x for x in cart_now["lines"] if x["id"] == line_id), None)
                    if not line:
                        return await i.followup.send("Line not found.", ephemeral=True)
                    if kind == "inc":
                        item = await self.db.get_item_by_id(line["item_id"])
                        max_qty = int(item.get("weekly_max") or 0) if item else 0
                        if max_qty > 0:
                            pending = await self.db.user_item_pending_qty(
                                i.user.id, line["item_id"]
                            )
                            if pending + 1 > max_qty:
                                return await i.followup.send(
                                    f"Weekly limit for {line['name']} is {max_qty}.",
                                    ephemeral=True,
                                )
                        new_qty = int(line["qty"]) + 1
                        await self.db.update_cart_qty(i.user.id, line_id, new_qty)
                    elif kind == "dec":
                        new_qty = int(line["qty"]) - 1
                        await self.db.update_cart_qty(i.user.id, line_id, new_qty)
                    else:
                        await self.db.remove_cart_line(i.user.id, line_id)
                    embed2, view2 = await self._render_panel(i.user)
                    await self._edit_panel(i, embed2, view2)

                return cb

            btn_plus.callback = make_cb("inc", ln["id"])
            btn_minus.callback = make_cb("dec", ln["id"])
            btn_del.callback = make_cb("del", ln["id"])
            # Replace +/-/delete controls with a single Edit Qty modal button
            btn_edit = discord.ui.Button(label="Edit Qty", style=discord.ButtonStyle.primary, custom_id=f"cart_edit:{ln['id']}", row=row)

            def make_edit_cb(line_id: int):
                async def cb(i: discord.Interaction):
                    class EditQtyModal(discord.ui.Modal, title="Edit Quantity"):
                        def __init__(self, cog: "ShopCog", line_id: int, current_qty: int, item_id: str, name: str):
                            super().__init__(timeout=300)
                            self.cog = cog
                            self.line_id = line_id
                            self.item_id = item_id
                            self.name = name
                            self.qty = discord.ui.TextInput(
                                label=f"New quantity for {name}", placeholder=str(current_qty), required=True, min_length=1, max_length=4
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
                            # Enforce weekly max with current line delta considered
                            item = await self.cog.db.get_item_by_id(self.item_id)
                            max_qty = int(item.get("weekly_max") or 0) if item else 0
                            if max_qty > 0 and new_qty > 0:
                                pending = await self.cog.db.user_item_pending_qty(mi.user.id, self.item_id)
                                cart_now = await self.cog.db.get_cart(mi.user.id)
                                existing = next((x for x in cart_now.get("lines", []) if x["id"] == self.line_id), None)
                                current_qty = int(existing["qty"]) if existing else 0
                                projected = pending - current_qty + new_qty
                                if projected > max_qty:
                                    return await mi.followup.send(
                                        f"Weekly limit for {self.name} is {max_qty}. You have {pending} pending.",
                                        ephemeral=True,
                                    )
                            await self.cog.db.update_cart_qty(mi.user.id, self.line_id, int(new_qty))
                            embed2, view2 = await self.cog._render_panel(mi.user)
                            await self.cog._edit_panel(mi, embed2, view2)

                    cart_now = await self.db.get_cart(i.user.id)
                    line = next((x for x in cart_now["lines"] if x["id"] == line_id), None)
                    if not line:
                        return await i.response.send_message("Line not found.", ephemeral=True)
                    modal = EditQtyModal(self, line_id, int(line["qty"]), line["item_id"], line["name"])
                    await i.response.send_modal(modal)

                return cb

            btn_edit.callback = make_edit_cb(ln["id"])
            view.add_item(btn_edit)

        # Row 2: navigation buttons to subviews
        btn_manage_cart = discord.ui.Button(label="Manage Cart", style=discord.ButtonStyle.primary, custom_id="manage_cart", row=2)
        btn_manage_chars = discord.ui.Button(label="Manage Characters", style=discord.ButtonStyle.secondary, custom_id="manage_chars", row=2)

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

        row = 2 + len(lines[:3])
        btn_clear = discord.ui.Button(
            emoji="🧹", label="Clear", style=discord.ButtonStyle.secondary, custom_id="cart_clear", row=row
        )
        btn_order = discord.ui.Button(
            emoji="✅",
            label="Order Items",
            style=discord.ButtonStyle.success,
            custom_id="cart_order",
            row=row,
            disabled=not lines,
        )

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
            channel = self.bot.get_channel(ORDERS_CHANNEL_ID)
            if channel is None:
                return await i.followup.send(
                    "Orders channel is not configured correctly.", ephemeral=True
                )

            desc = "\n".join(
                f"• **{ln['name']}** x{ln['qty']} — {self.sheet.format_cp(int(ln['price_cp']))} each"
                for ln in lines_now
            )
            total = sum(int(ln["qty"]) * int(ln["price_cp"]) for ln in lines_now)
            desc += f"\n\n**Total:** {self.sheet.format_cp(total)}"
            active_now = await self.db.get_active_character(i.user.id)
            if active_now:
                desc += f"\n**Character:** {active_now}"
            order_embed = discord.Embed(
                title=f"Order — {i.user}", description=desc, color=discord.Color.orange()
            )
            order_msg = await channel.send(embed=order_embed)
            await self.db.create_order_from_cart(i.user.id, order_msg.id)
            await order_msg.edit(view=TicketActions(self))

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
            desc = "\n".join(
                f"• [{ln['id']}] {ln['name']} x{ln['qty']} — {self.sheet.format_cp(int(ln['price_cp']))} each"
                for ln in lines[:25]
            )
            embed.add_field(name="Lines", value=desc, inline=False)
        else:
            embed.add_field(name="Lines", value="(empty)", inline=False)

        view = discord.ui.View(timeout=300)
        if lines:
            options = [
                discord.SelectOption(label=f"{ln['name']} x{ln['qty']}", value=str(ln['id']))
                for ln in lines[:25]
            ]
            line_select = discord.ui.Select(placeholder="Choose a line", options=options, row=0)

            async def on_pick(i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                # no-op; buttons read the current selection
                await i.followup.send("Line selected.", ephemeral=True)

            line_select.callback = on_pick
            view.add_item(line_select)

            btn_edit = discord.ui.Button(label="Edit Qty", style=discord.ButtonStyle.primary, row=1)
            btn_remove = discord.ui.Button(label="Remove Line", style=discord.ButtonStyle.danger, row=1)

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
                            pending = await self.cog.db.user_item_pending_qty(mi.user.id, line["item_id"])
                            current = int(line["qty"])
                            projected = pending - current + new_qty
                            if projected > max_qty:
                                return await mi.followup.send(
                                    f"Weekly limit for {line['name']} is {max_qty}. You have {pending} pending.",
                                    ephemeral=True,
                                )
                        await self.cog.db.update_cart_qty(mi.user.id, line_id, new_qty)
                        embed2, view2 = await self.cog._render_manage_cart(mi.user)
                        await self.cog._edit_panel(mi, embed2, view2)

                await i.response.send_modal(EditQtyModal(self))

            async def on_remove(i: discord.Interaction):
                if not line_select.values:
                    return await i.response.send_message("Pick a line first.", ephemeral=True)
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
            embed.add_field(name="Characters", value="\n".join(f"• {c}" for c in chars[:25]), inline=False)
        else:
            embed.add_field(name="Characters", value="(none)", inline=False)

        view = discord.ui.View(timeout=300)
        options = [discord.SelectOption(label=c, value=c) for c in chars[:25]] or [
            discord.SelectOption(label="(no characters)", value="", description="Add one below")
        ]
        char_select = discord.ui.Select(placeholder="Choose a character", options=options, row=0)

        async def on_pick(i: discord.Interaction):
            await i.response.defer(ephemeral=True)
            val = char_select.values[0]
            if val:
                await self.db.set_active_character(i.user.id, val)
                await i.followup.send(f"Selected {val}.", ephemeral=True)

        char_select.callback = on_pick
        view.add_item(char_select)

        btn_rename = discord.ui.Button(label="Rename", style=discord.ButtonStyle.primary, row=1)
        btn_delete = discord.ui.Button(label="Delete", style=discord.ButtonStyle.danger, row=1)
        btn_add = discord.ui.Button(label="Add New", style=discord.ButtonStyle.success, row=2)
        btn_back = discord.ui.Button(label="Back to Shop", style=discord.ButtonStyle.secondary, row=4)

        async def on_rename(i: discord.Interaction):
            if not char_select.values or not char_select.values[0]:
                return await i.response.send_message("Pick a character first.", ephemeral=True)
            old = char_select.values[0]

            class RenameModal(discord.ui.Modal, title="Rename Character"):
                def __init__(self, cog: "ShopCog"):
                    super().__init__(timeout=300)
                    self.cog = cog
                    self.name = discord.ui.TextInput(label="New name", max_length=64)
                    self.add_item(self.name)

                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    new = str(self.name.value).strip()
                    if not new:
                        return await mi.followup.send("Name cannot be empty.", ephemeral=True)
                    await self.cog.db.rename_character(mi.user.id, old, new)
                    await self.cog.db.set_active_character(mi.user.id, new)
                    embed2, view2 = await self.cog._render_manage_chars(mi.user)
                    await self.cog._edit_panel(mi, embed2, view2)

            await i.response.send_modal(RenameModal(self))

        async def on_delete(i: discord.Interaction):
            if not char_select.values or not char_select.values[0]:
                return await i.response.send_message("Pick a character first.", ephemeral=True)
            target = char_select.values[0]

            view_confirm = discord.ui.View(timeout=60)
            b_yes = discord.ui.Button(label="Yes", style=discord.ButtonStyle.danger)
            b_no = discord.ui.Button(label="No", style=discord.ButtonStyle.secondary)

            async def yes_cb(ii: discord.Interaction):
                await ii.response.defer(ephemeral=True)
                await self.db.delete_character(ii.user.id, target)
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
                    self.name = discord.ui.TextInput(label="Character Name", max_length=64)
                    self.add_item(self.name)

                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    name = str(self.name.value).strip()
                    if not name:
                        return await mi.followup.send("Name cannot be empty.", ephemeral=True)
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
    @app_commands.command(name="shop", description="Open the Stonewall Commisary shop")
    async def shop(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self._ensure_panel(interaction)
        embed, view = await self._render_panel(interaction.user)
        await self._edit_panel(interaction, embed, view)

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
        await interaction.followup.send(
            f"✅ Synced {n} item(s) from Sheets into the bot.", ephemeral=True
        )


# ---------- extension entry point ----------
async def setup(bot: commands.Bot):
    cog = ShopCog(bot)
    await bot.add_cog(cog)
    bot.add_view(TicketActions(cog))  # register persistent view
    bot.loop.create_task(cog.initial_sync())

