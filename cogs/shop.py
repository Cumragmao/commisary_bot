import os
import asyncio
import discord
from discord import app_commands
from discord.ext import commands
from sheets.manager import SheetManager
from utils.cart import Cart  # simple in-memory cart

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
        self.carts: dict[int, Cart] = {}  # user_id -> Cart

    # ------------- helpers -------------
    def _cart_for(self, user_id: int) -> Cart:
        if user_id not in self.carts:
            self.carts[user_id] = Cart()
        return self.carts[user_id]

    async def _send_storefront_view(self, interaction: discord.Interaction):
        items = await asyncio.to_thread(self.sheet.get_storefront_cached)
        if not items:
            return await interaction.followup.send("No items available right now.", ephemeral=True)

        embed = discord.Embed(
            title="🛒 Stonewall Commisary",
            description="Select an item to purchase.",
            color=discord.Color.blurple(),
        )

        # build select
        options = []
        for idx, it in enumerate(items[:25]):
            options.append(discord.SelectOption(
                label=it["name"][:100],
                value=f"{it['item_id']}::{idx}",
                description=f"{self.sheet.format_cp(it['price_cp'])} — {it['stock']} in stock"[:100],
            ))

        class QuantityModal(discord.ui.Modal, title="Enter Quantity"):
            def __init__(self, cog: "ShopCog", item: dict):
                super().__init__(timeout=300)
                self.cog = cog
                self.item = item
                self.qty = discord.ui.TextInput(label="Quantity", placeholder="e.g., 1", required=True, min_length=1, max_length=4)
                self.purpose = discord.ui.TextInput(label="Purpose (optional)", style=discord.TextStyle.paragraph, required=False)
                self.add_item(self.qty); self.add_item(self.purpose)

            async def on_submit(self, i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                # validate qty
                try:
                    qty = int(float(self.qty.value))
                    if qty <= 0:
                        return await i.followup.send("Quantity must be a positive number.", ephemeral=True)
                except Exception:
                    return await i.followup.send("Quantity must be a number.", ephemeral=True)

                # weekly cap enforcement
                bought = await asyncio.to_thread(self.cog.sheet.get_user_item_qty_last_7d, i.user.id, self.item["item_id"])
                allowed = max(0, min(self.item["stock"], self.item["weekly_max"] - bought))
                if allowed <= 0:
                    return await i.followup.send("You can't buy any more of this item this week (cap or stock).", ephemeral=True)
                if qty > allowed:
                    return await i.followup.send(f"Max allowed now is **{allowed}** (cap/stock).", ephemeral=True)

                # add to cart
                cart = self.cog._cart_for(i.user.id)
                cart.add(self.item["item_id"], self.item["name"], qty, int(self.item["price_cp"]))

                # show cart summary with actions
                await self.cog._send_cart_summary(i)

        async def on_pick(i: discord.Interaction):
            # Present a modal immediately (fast) and validate on submit
            chosen_id = select.values[0].split("::")[0]
            item = next((x for x in items if x["item_id"] == chosen_id), None)
            if not item:
                return await i.response.send_message("Item not found.", ephemeral=True)
            await i.response.send_modal(QuantityModal(self, item))

        select = discord.ui.Select(placeholder="Choose an item", options=options)
        select.callback = on_pick
        view = discord.ui.View(timeout=300)
        view.add_item(select)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    async def _send_cart_summary(self, interaction: discord.Interaction):
        cart = self._cart_for(interaction.user.id)
        if not cart.items:
            return await interaction.followup.send("Your cart is empty.", ephemeral=True)
        total_cp = cart.total_cp()
        lines = [f"• **{ci.name}** x{ci.qty} — {self.sheet.format_cp(ci.price_cp)} each" for ci in cart.items]
        desc = "\n".join(lines) + f"\n\n**Total:** {self.sheet.format_cp(total_cp)}"

        embed = discord.Embed(title="🧺 Your Cart", description=desc, color=discord.Color.green())

        class CartView(discord.ui.View):
            def __init__(self, cog: "ShopCog"):
                super().__init__(timeout=300)
                self.cog = cog

            @discord.ui.button(style=discord.ButtonStyle.secondary, label="Add more")
            async def add_more(self, btn: discord.ui.Button, i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                await self.cog._send_storefront_view(i)

            @discord.ui.button(style=discord.ButtonStyle.danger, label="Clear cart")
            async def clear_cart(self, btn: discord.ui.Button, i: discord.Interaction):
                self.cog.carts.pop(i.user.id, None)
                await i.response.defer(ephemeral=True)
                await i.followup.send("🧹 Cart cleared.", ephemeral=True)

            @discord.ui.button(style=discord.ButtonStyle.success, label="Checkout")
            async def checkout(self, btn: discord.ui.Button, i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                await self.cog._checkout(i)

        await interaction.followup.send(embed=embed, view=CartView(self), ephemeral=True)

    async def _checkout(self, interaction: discord.Interaction):
        cart = self._cart_for(interaction.user.id)
        if not cart.items:
            return await interaction.followup.send("Your cart is empty.", ephemeral=True)

        # Create staff ticket in orders channel
        channel = self.bot.get_channel(ORDERS_CHANNEL_ID)
        if channel is None:
            return await interaction.followup.send("Orders channel is not configured correctly.", ephemeral=True)

        # Build order text
        lines = [f"• **{ci.name}** x{ci.qty} — {self.sheet.format_cp(ci.price_cp)} each" for ci in cart.items]
        total_cp = cart.total_cp()
        order_embed = discord.Embed(
            title=f"New Order from {interaction.user}",
            description="\n".join(lines) + f"\n\n**Total:** {self.sheet.format_cp(total_cp)}",
            color=discord.Color.orange()
        )

        order_msg = await channel.send(embed=order_embed, content=None)
        thread = await channel.create_thread(
            name=f"Order-{interaction.user.name}",
            message=order_msg,
            auto_archive_duration=1440
        )

        # Write to Requests_Active (one row per item)
        for ci in cart.items:
            item = {"item_id": ci.item_id, "name": ci.name, "price_cp": ci.price_cp}
            await asyncio.to_thread(self.sheet.append_active_request,
                                    interaction.user.id, str(interaction.user), item, ci.qty, "", thread.id)

        # Post fulfill/cancel buttons in the thread
        class TicketActions(discord.ui.View):
            def __init__(self, cog: "ShopCog"):
                super().__init__(timeout=None)
                self.cog = cog

            async def _ensure_shopkeeper(self, i: discord.Interaction) -> bool:
                if not isinstance(i.user, discord.Member):
                    return False
                return any(r.id == SHOPKEEPER_ROLE_ID for r in i.user.roles)

            @discord.ui.button(style=discord.ButtonStyle.success, label="Fulfill")
            async def fulfill(self, btn: discord.ui.Button, i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                if not await self._ensure_shopkeeper(i):
                    return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
                ticket_id = i.channel.id if isinstance(i.channel, discord.Thread) else thread.id
                count = await asyncio.to_thread(self.cog.sheet.fulfill_all_by_ticket, ticket_id, str(i.user))
                await i.followup.send(f"✅ Fulfilled {count} line(s). Stock updated.", ephemeral=True)

            @discord.ui.button(style=discord.ButtonStyle.danger, label="Cancel")
            async def cancel(self, btn: discord.ui.Button, i: discord.Interaction):
                await i.response.defer(ephemeral=True)
                if not await self._ensure_shopkeeper(i):
                    return await i.followup.send("You need the Shopkeeper role to do that.", ephemeral=True)
                ticket_id = i.channel.id if isinstance(i.channel, discord.Thread) else thread.id
                count = await asyncio.to_thread(self.cog.sheet.cancel_all_by_ticket, ticket_id, str(i.user))
                await i.followup.send(f"🛑 Cancelled {count} line(s).", ephemeral=True)

        await thread.send(content="Shopkeeper actions:", view=TicketActions(self))

        # Clear cart and notify user
        self.carts.pop(interaction.user.id, None)
        await interaction.followup.send(f"✅ Order created: {thread.mention}", ephemeral=True)

    # ------------- Commands -------------

    @app_commands.command(name="shop", description="Open the Stonewall Commisary shop")
    async def shop(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self._send_storefront_view(interaction)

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
            for comp in (self.name,self.category,self.price,self.weekly,self.stock,self.note,self.for_sale):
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
