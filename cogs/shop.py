# cogs/shop.py

import os
import asyncio
import discord
from discord import app_commands
from discord.ext import commands
from sheets.manager import SheetManager
from utils.cart import Cart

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
        self.carts: dict[int, Cart] = {}       # user_id -> Cart
        self.panels: dict[int, int] = {}       # user_id -> ephemeral panel message_id

    # ----------------- helpers -----------------
    def _cart_for(self, user_id: int) -> Cart:
        if user_id not in self.carts:
            self.carts[user_id] = Cart()
        return self.carts[user_id]

    async def _ensure_panel(self, interaction: discord.Interaction) -> int:
        """
        Ensure the user has a single ephemeral 'panel' message.
        Returns the message ID (used to edit the panel).
        """
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            return msg_id
        # Create initial panel message
        msg = await interaction.followup.send("Loading shop…", ephemeral=True)
        self.panels[interaction.user.id] = msg.id
        return msg.id

    async def _edit_panel(self, interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View):
        """
        Edit the user's panel message in-place.
        Falls back to a fresh ephemeral message if we lost the original.
        """
        msg_id = self.panels.get(interaction.user.id)
        if msg_id:
            try:
                await interaction.followup.edit_message(message_id=msg_id, embed=embed, view=view)
                return
            except discord.NotFound:
                # panel vanished; create a new one
                pass
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        self.panels[interaction.user.id] = msg.id

    # ----------------- renderers -----------------
    def _render_storefront(self, items: list[dict]) -> tuple[discord.Embed, discord.ui.View]:
        embed = discord.Embed(
            title="🛒 Stonewall Commisary",
            description="Select an item to purchase.",
            color=discord.Color.blurple(),
        )

        options = []
        for idx, it in enumerate(items[:25]):
            options.append(discord.SelectOption(
                label=it["name"][:100],
                value=f"{it['item_id']}::{idx}",
                description=f"{self.sheet.format_cp(it['price_cp'])} — {it['stock']} in stock"[:100],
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
                    # validate qty
                    try:
                        qty = int(float(self.qty.value))
                        if qty <= 0:
                            return await mi.followup.send("Quantity must be a positive number.", ephemeral=True)
                    except Exception:
                        return await mi.followup.send("Quantity must be a number.", ephemeral=True)

                    # weekly cap & stock check
                    bought = await asyncio.to_thread(self.cog.sheet.get_user_item_qty_last_7d, mi.user.id, self.item["item_id"])
                    allowed = max(0, min(self.item["stock"], self.item["weekly_max"] - bought))
                    if allowed <= 0:
                        return await mi.followup.send("You can't buy any more of this item this week (cap/stock).", ephemeral=True)
                    if qty > allowed:
                        return await mi.followup.send(f"Max allowed now is **{allowed}** (cap/stock).", ephemeral=True)

                    # add to cart and show cart
                    cart = self.cog._cart_for(mi.user.id)
                    cart.add(self.item["item_id"], self.item["name"], qty, int(self.item["price_cp"]))
                    embed2, view2 = self.cog._render_cart(mi.user.id)
                    await self.cog._edit_panel(mi, embed2, view2)

            await i.response.send_modal(QuantityModal(self, item))

        select.callback = on_pick
        view = discord.ui.View(timeout=300)
        view.add_item(select)
        return embed, view

    def _render_cart(self, user_id: int) -> tuple[discord.Embed, discord.ui.View]:
        cart = self._cart_for(user_id)
        if not cart.items:
            embed = discord.Embed(title="🧺 Your Cart", description="Your cart is empty.", color=discord.Color.green())
            view = discord.ui.View(timeout=300)
            return embed, view

        total_cp = cart.total_cp()
        lines = [f"• **{ci.name}** x{ci.qty} — {self.sheet.format_cp(ci.price_cp)} each" for ci in cart.items]
        desc = "\n".join(lines) + f"\n\n**Total:** {self.sheet.format_cp(total_cp)}"
        embed = discord.Embed(title="🧺 Your Cart", description=desc, color=discord.Color.green())

        class CartView(discord.ui.View):
            def __init__(self, cog: "ShopCog", uid: int):
                super().__init__(timeout=300)
                self.cog = cog
                self.uid = uid

            @discord.ui.button(style=discord.ButtonStyle.secondary, label="Add more")
            async def add_more(self, interaction: discord.Interaction, button: discord.ui.Button):
                await interaction.response.defer(ephemeral=True)
                items = await asyncio.to_thread(self.cog.sheet.get_storefront_cached)
                embed2, view2 = self.cog._render_storefront(items)
                await self.cog._edit_panel(interaction, embed2, view2)

            @discord.ui.button(style=discord.ButtonStyle.danger, label="Clear cart")
            async def clear_cart(self, interaction: discord.Interaction, button: discord.ui.Button):
                self.cog.carts.pop(self.uid, None)
                await interaction.response.defer(ephemeral=True)
                embed2, view2 = self.cog._render_cart(self.uid)
                await self.cog._edit_panel(interaction, embed2, view2)

            @discord.ui.button(style=discord.ButtonStyle.success, label="Checkout")
            async def checkout(self, interaction: discord.Interaction, button: discord.ui.Button):
                await interaction.response.defer(ephemeral=True)
                await self.cog._checkout(interaction)

        view = CartView(self, user_id)
        return embed, view

    # ----------------- flows -----------------
    async def _show_storefront_panel(self, interaction: discord.Interaction):
        await self._ensure_panel(interaction)
        items = await asyncio.to_thread(self.sheet.get_storefront_cached)
        embed, view = self._render_storefront(items)
        await self._edit_panel(interaction, embed, view)

    async def _checkout(self, interaction: discord.Interaction):
        cart = self._cart_for(interaction.user.id)
        if not cart.items:
            return await interaction.followup.send("Your cart is empty.", ephemeral=True)

        channel = self.bot.get_channel(ORDERS_CHANNEL_ID)
        if channel is None:
            return await interaction.followup.send("Orders channel is not configured correctly.", ephemeral=True)

        # Order summary
        lines = [f"• **{ci.name}** x{ci.qty} — {self.sheet.format_cp(ci.price_cp)} each" for ci in cart.items]
        total_cp = cart.total_cp()
        order_embed = discord.Embed(
            title=f"New Order from {interaction.user}",
            description="\n".join(lines) + f"\n\n**Total:** {self.sheet.format_cp(total_cp)}",
            color=discord.Color.orange()
        )

        # Post a single message (no per-order thread)
        order_msg = await channel.send(embed=order_embed)

        # Write to Requests_Active (one row per line item) with Ticket ID = order message id
        for ci in cart.items:
            item = {"item_id": ci.item_id, "name": ci.name, "price_cp": ci.price_cp}
            await self.sheet.append_active_request(
                interaction.user.id, str(interaction.user), item, ci.qty, "", order_msg.id
            )

        # Ticket actions on the order message
        class TicketActions(discord.ui.View):
            def __init__(self, cog: "ShopCog"):
                super().__init__(timeout=None)
                self.cog = cog

            async def _ensure_shopkeeper(self, i: discord.Interaction) -> bool:
                if not isinstance(i.user, discord.Member):
                    return False
                return any(r.id == SHOPKEEPER_ROLE_ID for r in i.user.roles)

            @discord.ui.button(style=discord.ButtonStyle.success, label="Fulfill")
            async def fulfill(self, i: discord.Interaction, button: discord.ui.Button):
                await i.response.defer(ephemeral=True)
                if not await self._ensure_shopkeeper(i):
                    return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
                ticket_id = i.message.id  # order message id
                count = await self.cog.sheet.fulfill_all_by_ticket(ticket_id, str(i.user))
                await i.followup.send(f"✅ Fulfilled {count} line(s). Stock updated.", ephemeral=True)

            @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel")
            async def cancel(self, i: discord.Interaction, button: discord.ui.Button):
                await i.response.defer(ephemeral=True)
                if not await self._ensure_shopkeeper(i):
                    return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
                ticket_id = i.message.id
                count = await self.cog.sheet.cancel_all_by_ticket(ticket_id, str(i.user))
                await i.followup.send(f"🛑 Cancelled {count} line(s).", ephemeral=True)

        await order_msg.edit(view=TicketActions(self))

        # Clear cart & update panel
        self.carts.pop(interaction.user.id, None)
        await interaction.followup.send(f"✅ Order created: {order_msg.jump_url}", ephemeral=True)
        # Optionally take the user back to storefront
        items = await asyncio.to_thread(self.sheet.get_storefront_cached)
        embed, view = self._render_storefront(items)
        await self._edit_panel(interaction, embed, view)

    # ----------------- commands -----------------
    @app_commands.command(name="shop", description="Open the Stonewall Commisary shop")
    async def shop(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self._show_storefront_panel(interaction)

    class AddItemModal(discord.ui.Modal, title="Add Inventory Item"):
        def __init__(self, cog: "ShopCog"):
            super().__init__(timeout=300)
            self.cog = cog
            self.name = discord.ui.TextInput(label="Name", min_length=2, max_length=80, required=True)
            self.category = discord.ui.TextInput(label="Category (e.g., Consumes, Materials)", required=True)
            self.price = discord.ui.TextInput(label="Price (cp)", placeholder="e.g., 22000 for 2g 20s", required=True)
            self.weekly = discord.ui.TextInput(label="Weekly Max", placeholder="e.g., 5", required=True)
            self.stock = discord.ui.TextInput(label="Starting Stock", placeholder="e.g., 10", required=True)
            self.note = discord.ui.TextInput(label="Note (optional)", style=discord.TextStyle.paragraph, required=False)
            self.for_sale = discord.ui.TextInput(label="Put on Storefront now? (yes/no)", required=True, default="yes")
            for comp in (self.name, self.category, self.price, self.weekly, self.stock, self.note, self.for_sale):
                self.add_item(comp)

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            def to_bool(s: str) -> bool: return str(s).strip().lower() in {"1","true","yes","y"}
            try:
                item_id = await self.cog.sheet.add_inventory_item(
                    name=str(self.name.value),
                    category=str(self.category.value),
                    price_cp=int(float(self.price.value)),
                    weekly_max=int(float(self.weekly.value)),
                    stock=int(float(self.stock.value)),
                    note=str(self.note.value or ""),
                    for_sale=to_bool(self.for_sale.value),
                )
            except Exception as e:
                return await interaction.followup.send(f"Error adding item: `{e}`", ephemeral=True)
            await interaction.followup.send(f"✅ Added **{self.name.value}** with ID `{item_id}`.", ephemeral=True)

    @app_commands.command(name="shopkeeper_add_item", description="Add a new item to Inventory")
    @is_shopkeeper()
    async def shopkeeper_add_item(self, interaction: discord.Interaction):
        await interaction.response.send_modal(self.AddItemModal(self))

    class RestockModal(discord.ui.Modal, title="Restock Item"):
        def __init__(self, cog: "ShopCog"):
            super().__init__(timeout=300)
            self.cog = cog
            self.identifier = discord.ui.TextInput(label="Item ID or Name", required=True)
            self.qty = discord.ui.TextInput(label="Quantity to add", required=True, placeholder="e.g., 5")
            self.add_item(self.identifier); self.add_item(self.qty)

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            try:
                new_stock = await self.cog.sheet.restock_item(str(self.identifier.value), int(float(self.qty.value)))
            except Exception as e:
                return await interaction.followup.send(f"Error: `{e}`", ephemeral=True)
            await interaction.followup.send(f"✅ New stock: {new_stock}", ephemeral=True)

    @app_commands.command(name="shopkeeper_restock", description="Increase stock for an item")
    @is_shopkeeper()
    async def shopkeeper_restock(self, interaction: discord.Interaction):
        await interaction.response.send_modal(self.RestockModal(self))


async def setup(bot: commands.Bot):
    await bot.add_cog(ShopCog(bot))
