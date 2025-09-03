# cogs/shop.py

import os
import asyncio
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
                items.append({
                    "item_id": r.get("item_id") or (r.get("name","").lower().replace(" ", "-") or "item"),
                    "name": r["name"],
                    "price_cp": int(r.get("price_cp") or 0),
                    "weekly_max": int(r.get("weekly_max") or 0),
                    "note": r.get("note", ""),
                    "category": r.get("category", ""),
                    "for_sale": 1,
                })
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

    async def _edit_panel(self, interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View):
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            try:
                await interaction.followup.edit_message(message_id=msg_id, embed=embed, view=view)
                return
            except discord.NotFound:
                pass
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        self.panels[interaction.user.id] = msg.id

    # ---------- storefront render ----------
    def _embed_storefront(self, items: list[dict]) -> tuple[discord.Embed, discord.ui.View]:
        embed = discord.Embed(
            title="🛒 Stonewall Commisary",
            description="Select an item to add to your order.",
            color=discord.Color.blurple(),
        )

<<<<<<< ours
        if lines:
            cart_desc = "\n".join(
                f"• **{ln['name']}** x{ln['qty']} — {self.sheet.format_cp(int(ln['price_cp']))} each"
                for ln in lines
            )
            total = sum(int(ln["qty"]) * int(ln["price_cp"]) for ln in lines)
            cart_desc += f"\n\n**Total:** {self.sheet.format_cp(total)}"
        else:
            cart_desc = "*(empty)*"
        embed.add_field(name="Your Cart", value=cart_desc, inline=False)

        view = discord.ui.View(timeout=300)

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
            select = discord.ui.Select(placeholder="Choose an item", options=options)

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

<<<<<<< ours
=======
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

>>>>>>> theirs
                        await self.cog.db.add_to_cart(
                            mi.user.id,
                            item["item_id"],
                            item["name"],
                            qty,
                            int(item["price_cp"]),
                            purpose=str(self.purpose.value or ""),
=======
        options = []
        for idx, it in enumerate(items[:25]):
            options.append(discord.SelectOption(
                label=it["name"][:100],
                value=f"{it['item_id']}::{idx}",
                description=f"{self.sheet.format_cp(int(it['price_cp']))} — Weekly max {int(it.get('weekly_max',0))}"[:100],
            ))

        select = discord.ui.Select(placeholder="Choose an item", options=options)

        async def on_pick(i: discord.Interaction):
            chosen_id = select.values[0].split("::")[0]
            item = next((x for x in items if x["item_id"] == chosen_id), None)
            if not item:
                return await i.response.send_message("Item not found.", ephemeral=True)

            class QuantityModal(discord.ui.Modal, title="Enter Quantity"):
                def __init__(self, cog: "ShopCog", item: dict):
                    super().__init__(timeout=300)
                    self.cog = cog
                    self.item = item
                    self.qty = discord.ui.TextInput(label="Quantity", placeholder="e.g., 1", required=True, min_length=1, max_length=4)
                    self.purpose = discord.ui.TextInput(label="Purpose (optional)", style=discord.TextStyle.paragraph, required=False)
                    self.add_item(self.qty); self.add_item(self.purpose)

                async def on_submit(self, mi: discord.Interaction):
                    await mi.response.defer(ephemeral=True)
                    try:
                        qty = int(float(self.qty.value))
                        if qty <= 0:
                            return await mi.followup.send("Quantity must be a positive number.", ephemeral=True)
                    except Exception:
                        return await mi.followup.send("Quantity must be a number.", ephemeral=True)

                    # find or create one order message per user
                    order = await self.cog.db.get_open_order_for_user(mi.user.id)
                    channel = self.cog.bot.get_channel(ORDERS_CHANNEL_ID)
                    if channel is None:
                        return await mi.followup.send("Orders channel is not configured correctly.", ephemeral=True)

                    if order is None:
                        # new order message
                        preview = f"• **{self.item['name']}** x{qty} — {self.cog.sheet.format_cp(int(self.item['price_cp']))} each"
                        order_embed = discord.Embed(
                            title=f"Order — {mi.user}",
                            description=preview,
                            color=discord.Color.orange()
>>>>>>> theirs
                        )
                        order_msg = await channel.send(embed=order_embed)
                        order_id = await self.cog.db.create_order(mi.user.id, order_msg.id)
                        await order_msg.edit(view=self.cog._ticket_actions_view())
                    else:
                        order_id = int(order["order_id"])
                        order_msg = await channel.fetch_message(int(order["message_id"]))

                    # append line in DB
                    await self.cog.db.add_line(order_id, item["item_id"], item["name"], qty, int(item["price_cp"]),
                                               purpose=str(self.purpose.value or ""))

                    # update order message
                    await self.cog._refresh_order_message(order_msg, order_id)

                    # back to storefront
                    items2 = await self.cog.db.get_storefront()
                    embed2, view2 = self.cog._embed_storefront(items2)
                    await self.cog._edit_panel(mi, embed2, view2)

            await i.response.send_modal(QuantityModal(self, item))

<<<<<<< ours
<<<<<<< ours
            async def make_cb(kind: str, line_id: int):
=======
            def make_cb(kind: str, line_id: int):
>>>>>>> theirs
                async def cb(i: discord.Interaction):
                    await i.response.defer(ephemeral=True)
                    cart_now = await self.db.get_cart(i.user.id)
                    line = next((x for x in cart_now["lines"] if x["id"] == line_id), None)
                    if not line:
                        return await i.followup.send("Line not found.", ephemeral=True)
                    if kind == "inc":
<<<<<<< ours
=======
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
>>>>>>> theirs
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
            view.add_item(btn_plus)
            view.add_item(btn_minus)
            view.add_item(btn_del)

        row = len(lines[:4]) + 1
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
=======
        select.callback = on_pick
        view = discord.ui.View(timeout=300)
        view.add_item(select)
        return embed, view
>>>>>>> theirs

    async def _refresh_order_message(self, order_msg: discord.Message, order_id: int):
        lines = await self.db.get_lines(order_id)
        total_cp = await self.db.order_total_cp(order_id)
        desc = "\n".join(
            f"• **{ln['name']}** x{ln['qty']} — {self.sheet.format_cp(int(ln['price_cp']))} each"
            for ln in lines
        )
        desc += f"\n\n**Total:** {self.sheet.format_cp(total_cp)}"
        title = order_msg.embeds[0].title if order_msg.embeds else f"Order — {order_msg.author}"
        embed = discord.Embed(title=title, description=desc, color=discord.Color.orange())
        await order_msg.edit(embed=embed, view=self._ticket_actions_view())

    def _ticket_actions_view(self) -> discord.ui.View:
        cog = self

        class TicketActions(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=None)

            async def _ensure_shopkeeper(self, i: discord.Interaction) -> bool:
                if not isinstance(i.user, discord.Member):
                    return False
                return any(r.id == SHOPKEEPER_ROLE_ID for r in i.user.roles)

            @discord.ui.button(style=discord.ButtonStyle.success, label="Fulfill")
            async def fulfill(self, i: discord.Interaction, button: discord.ui.Button):
                await i.response.defer(ephemeral=True)
                if not await self._ensure_shopkeeper(i):
                    return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)

                order = await cog.db.get_order_by_message(i.message.id)
                if not order:
                    return await i.followup.send("Order not found.", ephemeral=True)
                order_id = int(order["order_id"])
                lines = await cog.db.get_lines(order_id)

                # Write to Sheets (log + decrement stock)
                await cog.sheet.log_lines_to_requests(
                    lines=lines,
                    discord_id=int(order["user_id"]),
                    discord_name=str(i.guild.get_member(int(order["user_id"])) or order["user_id"]),
                    ticket_id=i.message.id,
                    status="Fulfilled",
                    assigned_to=str(i.user),
                    decrement_stock=True,
                )

                await cog.db.close_order(order_id, "fulfilled")
                await i.followup.send("✅ Fulfilled. Logged to Sheets and stock updated.", ephemeral=True)

            @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel")
            async def cancel(self, i: discord.Interaction, button: discord.ui.Button):
                await i.response.defer(ephemeral=True)
                if not await self._ensure_shopkeeper(i):
                    return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)

                order = await cog.db.get_order_by_message(i.message.id)
                if not order:
                    return await i.followup.send("Order not found.", ephemeral=True)
                order_id = int(order["order_id"])
                lines = await cog.db.get_lines(order_id)

                # Write to Sheets (log as Cancelled; no stock change)
                await cog.sheet.log_lines_to_requests(
                    lines=lines,
                    discord_id=int(order["user_id"]),
                    discord_name=str(i.guild.get_member(int(order["user_id"])) or order["user_id"]),
                    ticket_id=i.message.id,
                    status="Cancelled",
                    assigned_to=str(i.user),
                    decrement_stock=False,
                )

                await cog.db.close_order(order_id, "cancelled")
                await i.followup.send("🛑 Cancelled. Logged to Sheets.", ephemeral=True)

        return TicketActions()

    # ---------- commands ----------
    @app_commands.command(name="shop", description="Open the Stonewall Commisary shop")
    async def shop(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self._ensure_panel(interaction)
        items = await self.db.get_storefront()
        if not items:
            embed = discord.Embed(
                title="🛒 Stonewall Commisary",
                description="No items are available right now.\n\n*(Shopkeepers: run `/shopkeeper_sync_prices` to pull the current price list from Sheets.)*",
                color=discord.Color.blurple()
            )
            return await self._edit_panel(interaction, embed, discord.ui.View())
        embed, view = self._embed_storefront(items)
        await self._edit_panel(interaction, embed, view)

    @app_commands.command(
        name="shopkeeper_sync_prices",
        description="Pull the current Storefront from Sheets into the bot (names/prices/weeklies; no stock)."
    )
    @is_shopkeeper()
    async def shopkeeper_sync_prices(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        rows = await asyncio.to_thread(self.sheet.get_storefront)
        items = []
        for r in rows:
            items.append({
                "item_id": r.get("item_id") or (r.get("name","").lower().replace(" ", "-") or "item"),
                "name": r["name"],
                "price_cp": int(r.get("price_cp") or 0),
                "weekly_max": int(r.get("weekly_max") or 0),
                "note": r.get("note", ""),
                "category": r.get("category", ""),
                "for_sale": 1,
            })
        n = await self.db.upsert_items(items)
        await interaction.followup.send(f"✅ Synced {n} item(s) from Sheets into the bot.", ephemeral=True)

# ---------- extension entry point ----------
async def setup(bot: commands.Bot):
    cog = ShopCog(bot)
    await bot.add_cog(cog)
    # kickoff first-run sync in the background (non-blocking)
    bot.loop.create_task(cog.initial_sync())
