# cogs/shop.py

import os
import asyncio
import discord
from discord import app_commands
from discord.ext import commands
from sheets.manager import SheetManager

SHEET_NAME = os.getenv("GOOGLE_SHEET_NAME", "Stonewall_Commisary")
SHOPKEEPER_ROLE_ID = int(os.getenv("SHOPKEEPER_ROLE_ID", "0"))


def is_shopkeeper():
    async def predicate(interaction: discord.Interaction) -> bool:
        # Only allow members with the Shopkeeper role ID
        if not isinstance(interaction.user, discord.Member):
            return False
        return any(r.id == SHOPKEEPER_ROLE_ID for r in interaction.user.roles)
    return app_commands.check(predicate)


class ShopCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        creds = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.sheet = SheetManager(SHEET_NAME, credentials_file=creds)

    # -----------------------------
    # Customer-facing: /shop
    # -----------------------------
    @app_commands.command(name="shop", description="Open the Stonewall Commisary shop")
    async def shop(self, interaction: discord.Interaction):
        # Acknowledge immediately to avoid "Unknown interaction" if Sheets is slow
        await interaction.response.defer(ephemeral=True)

        # Pull storefront items off the main thread
        items = await asyncio.to_thread(self.sheet.get_storefront)

        if not items:
            return await interaction.followup.send("No items available right now.", ephemeral=True)

        embed = discord.Embed(
            title="🛒 Stonewall Commisary",
            description="Select an item to purchase.",
            color=discord.Color.blurple(),
        )

        # Build dropdown options (max 25)
        options: list[discord.SelectOption] = []
        for idx, it in enumerate(items[:25]):
            label = it["name"][:100]
            value = f"{it['item_id']}::{idx}"  # unique/stable
            desc = f"{self.sheet.format_cp(it['price_cp'])} — {it['stock']} in stock"
            options.append(discord.SelectOption(label=label, value=value, description=desc[:100]))

        select = discord.ui.Select(placeholder="Choose an item", options=options)

        async def on_pick(i: discord.Interaction):
            # This callback is quick (no Sheets call), so we can reply directly.
            chosen_id = select.values[0].split("::")[0]
            item = next((x for x in items if x["item_id"] == chosen_id), None)
            if not item:
                return await i.response.send_message("Item not found.", ephemeral=True)
            await i.response.send_message(
                f"You chose **{item['name']}** ({self.sheet.format_cp(item['price_cp'])}). "
                f"Quantity & checkout coming next.",
                ephemeral=True
            )

        select.callback = on_pick
        view = discord.ui.View(timeout=300)
        view.add_item(select)

        # After deferring, use followup.send
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    # -----------------------------
    # Admin: Add Item
    # -----------------------------
    class AddItemModal(discord.ui.Modal, title="Add Inventory Item"):
        def __init__(self, cog: "ShopCog"):
            super().__init__(timeout=300)
            self.cog = cog

            self.name = discord.ui.TextInput(
                label="Name", min_length=2, max_length=80, required=True
            )
            self.category = discord.ui.TextInput(
                label="Category (e.g., Consumes, Materials)", required=True
            )
            self.price = discord.ui.TextInput(
                label="Price (cp)", placeholder="e.g., 22000 for 2g 20s", required=True
            )
            self.weekly = discord.ui.TextInput(
                label="Weekly Max", placeholder="e.g., 5", required=True
            )
            self.stock = discord.ui.TextInput(
                label="Starting Stock", placeholder="e.g., 10", required=True
            )
            self.note = discord.ui.TextInput(
                label="Note (optional)", style=discord.TextStyle.paragraph, required=False
            )
            self.for_sale = discord.ui.TextInput(
                label="Put on Storefront now? (yes/no)", required=True, default="yes"
            )

            for comp in (self.name, self.category, self.price, self.weekly, self.stock, self.note, self.for_sale):
                self.add_item(comp)

        async def on_submit(self, interaction: discord.Interaction):
            def to_bool(s: str) -> bool:
                return str(s).strip().lower() in {"1", "true", "yes", "y"}

            # Defer in case gspread is slow
            await interaction.response.defer(ephemeral=True)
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

            await interaction.followup.send(
                f"✅ Added **{self.name.value}** with ID `{item_id}`.", ephemeral=True
            )

    @app_commands.command(name="shopkeeper_add_item", description="Add a new item to Inventory")
    @is_shopkeeper()
    async def shopkeeper_add_item(self, interaction: discord.Interaction):
        await interaction.response.send_modal(self.AddItemModal(self))

    # -----------------------------
    # Admin: Restock
    # -----------------------------
    class RestockModal(discord.ui.Modal, title="Restock Item"):
        def __init__(self, cog: "ShopCog"):
            super().__init__(timeout=300)
            self.cog = cog

            self.identifier = discord.ui.TextInput(
                label="Item ID or Name", required=True
            )
            self.qty = discord.ui.TextInput(
                label="Quantity to add", placeholder="e.g., 5", required=True
            )

            self.add_item(self.identifier)
            self.add_item(self.qty)

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            try:
                new_stock = await self.cog.sheet.restock_item(
                    str(self.identifier.value),
                    int(float(self.qty.value))
                )
            except Exception as e:
                return await interaction.followup.send(f"Error: `{e}`", ephemeral=True)

            await interaction.followup.send(f"✅ New stock: {new_stock}", ephemeral=True)

    @app_commands.command(name="shopkeeper_restock", description="Increase stock for an item")
    @is_shopkeeper()
    async def shopkeeper_restock(self, interaction: discord.Interaction):
        await interaction.response.send_modal(self.RestockModal(self))


async def setup(bot: commands.Bot):
    await bot.add_cog(ShopCog(bot))
