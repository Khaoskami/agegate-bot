"""Admin cog — server management commands for AgeGate."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ── API Key Management ────────────────────────────────────────────

    @app_commands.command(name="get-api-key", description="Get your server's dashboard API key")
    @app_commands.checks.has_permissions(administrator=True)
    async def get_api_key(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        settings = await db.get_guild_settings(interaction.guild.id)

        if settings and settings.get("api_key_hash"):
            # Key already exists — plaintext not recoverable
            await interaction.followup.send(
                embed=discord.Embed(
                    title="\U0001f511 API Key Already Generated",
                    description=(
                        "Your server already has an API key. The plaintext was shown once at creation "
                        "and cannot be retrieved.\n\n"
                        "Use `/regen-api-key` to generate a new key (invalidates the old one)."
                    ),
                    color=0xFEE75C,
                )
            )
            return

        # Register guild and generate new key
        api_key = await db.register_guild(
            interaction.guild.id, interaction.guild.name, interaction.guild.owner_id
        )

        base_url = self.bot.app_config.web_base_url
        embed = discord.Embed(
            title="\U0001f511 Dashboard API Key",
            description=(
                f"**Your API Key:**\n```\n{api_key}\n```\n"
                f"**Dashboard URL:** {base_url}\n\n"
                "Use this key to log into the web dashboard and access the JSON API.\n"
                "\u26a0\ufe0f **This key is shown once.** Save it now \u2014 it cannot be retrieved later."
            ),
            color=0x5865F2,
        )
        embed.set_footer(text="Use /regen-api-key to rotate this key")
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="regen-api-key", description="Rotate your server's API key (invalidates the old one)")
    @app_commands.checks.has_permissions(administrator=True)
    async def regen_api_key(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        new_key = await db.rotate_api_key(interaction.guild.id)
        await db.audit("API_KEY_ROTATED", guild_id=interaction.guild.id, actor_id=interaction.user.id)

        embed = discord.Embed(
            title="\U0001f504 API Key Rotated",
            description=(
                f"**New API Key:**\n```\n{new_key}\n```\n"
                "\u26a0\ufe0f The old key is now invalid. **This key is shown once.**"
            ),
            color=0x57F287,
        )
        await interaction.followup.send(embed=embed)

    # ── User Status ───────────────────────────────────────────────────

    @app_commands.command(name="verify-status", description="Check a user's verification status")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def verify_status(self, interaction: discord.Interaction, user: discord.User) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        verification = await db.get_verification(user.id)
        agreement = await db.get_agreement_by_user(user.id)
        guilds = await db.get_user_guilds(user.id)

        embed = discord.Embed(
            title=f"\U0001f4cb Status: {user.name}",
            color=0x5865F2,
        )
        embed.add_field(name="User ID", value=f"`{user.id}`", inline=True)

        if verification:
            embed.add_field(name="Verified", value="\u2705 Yes", inline=True)
            embed.add_field(name="Age", value=str(verification.get("age_detected", "N/A")), inline=True)
            embed.add_field(name="Tamper Score", value=f"{verification.get('tamper_score', 0):.3f}", inline=True)
            embed.add_field(name="OCR Confidence", value=f"{verification.get('confidence', 0):.1%}", inline=True)
        else:
            embed.add_field(name="Verified", value="\u274c No", inline=True)

        if agreement:
            status = "\U0001f7e2 Active" if not agreement.get("revoked") else "\U0001f534 Revoked"
            embed.add_field(name="Agreement", value=f"`{agreement['agreement_id']}` \u2014 {status}", inline=False)
            embed.add_field(name="Signed", value=agreement["signed_at"][:10], inline=True)
            embed.add_field(name="Version", value=str(agreement.get("version", 1)), inline=True)
        else:
            embed.add_field(name="Agreement", value="\u274c Not signed", inline=False)

        if guilds:
            guild_list = ", ".join(g["guild_name"] for g in guilds[:10])
            embed.add_field(name=f"Servers ({len(guilds)})", value=guild_list, inline=False)

        await interaction.followup.send(embed=embed)

    # ── Statistics ────────────────────────────────────────────────────

    @app_commands.command(name="verify-stats", description="View verification statistics")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def verify_stats(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        guild_stats = await db.get_guild_stats(interaction.guild.id)
        global_stats = await db.get_global_stats()

        embed = discord.Embed(title="\U0001f4ca Verification Statistics", color=0x5865F2)
        embed.add_field(
            name=f"\U0001f4cd {interaction.guild.name}",
            value=(
                f"Verified Members: **{guild_stats['total_verified']}**\n"
                f"With Agreement: **{guild_stats['with_agreement']}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="\U0001f310 Global",
            value=(
                f"Total Verifications: **{global_stats['total_verifications']}**\n"
                f"Active Agreements: **{global_stats['total_agreements']}**\n"
                f"Connected Servers: **{global_stats['total_guilds']}**"
            ),
            inline=True,
        )
        await interaction.followup.send(embed=embed)

    # ── View Agreement ────────────────────────────────────────────────

    @app_commands.command(name="view-agreement", description="View a user's agreement summary")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def view_agreement(self, interaction: discord.Interaction, user: discord.User) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        agreement = await db.get_agreement_by_user(user.id)
        if not agreement:
            await interaction.followup.send("\u274c No agreement found for this user.")
            return

        status = "\U0001f7e2 Active" if not agreement.get("revoked") else "\U0001f534 Revoked"
        embed = discord.Embed(
            title=f"\U0001f4dc Agreement: {user.name}",
            color=0x57F287 if not agreement.get("revoked") else 0xED4245,
        )
        embed.add_field(name="Agreement ID", value=f"`{agreement['agreement_id']}`", inline=True)
        embed.add_field(name="Status", value=status, inline=True)
        embed.add_field(name="Version", value=str(agreement.get("version", 1)), inline=True)
        embed.add_field(name="Signed At", value=agreement["signed_at"][:19], inline=True)
        embed.add_field(name="Hash", value=f"`{agreement['document_hash'][:24]}\u2026`", inline=False)

        if agreement.get("revoked"):
            embed.add_field(name="Revoked At", value=agreement.get("revoked_at", "N/A")[:19], inline=True)

        await interaction.followup.send(embed=embed)

    # ── Audit Log ─────────────────────────────────────────────────────

    @app_commands.command(name="audit-log", description="View recent audit log entries")
    @app_commands.checks.has_permissions(administrator=True)
    async def audit_log(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        entries = await db.get_audit_log(guild_id=interaction.guild.id, limit=15)

        if not entries:
            await interaction.followup.send("\U0001f4cb No audit entries found.")
            return

        lines = []
        for e in entries:
            ts = e["timestamp"][:16]
            uid = e.get("user_id", "\u2014")
            lines.append(f"`{ts}` **{e['action']}** \u2014 User: `{uid}`")
            if e.get("details"):
                lines.append(f"  \u21b3 {e['details'][:100]}")

        embed = discord.Embed(
            title=f"\U0001f4cb Audit Log \u2014 {interaction.guild.name}",
            description="\n".join(lines)[:4000],
            color=0x2B2D31,
        )
        await interaction.followup.send(embed=embed)

    # ── Purge User (GDPR) ────────────────────────────────────────────

    @app_commands.command(name="purge-user", description="GDPR: Delete ALL data for a user")
    @app_commands.checks.has_permissions(administrator=True)
    async def purge_user(self, interaction: discord.Interaction, user: discord.User) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        storage = self.bot.storage_manager

        # Delete temp records
        verification = await db.get_verification(user.id)
        if verification:
            storage.delete(verification["verification_id"])

        await db.purge_user(user.id)
        await db.audit(
            "USER_DATA_PURGED",
            user.id,
            interaction.guild.id,
            f"Purged by admin",
            actor_id=interaction.user.id,
        )

        embed = discord.Embed(
            title="\U0001f5d1\ufe0f User Data Purged",
            description=(
                f"All data for {user.mention} (`{user.id}`) has been deleted:\n"
                "\u2022 Verification record\n"
                "\u2022 Signed agreement\n"
                "\u2022 Guild membership records\n"
                "\u2022 Temporary encrypted records"
            ),
            color=0xED4245,
        )
        await interaction.followup.send(embed=embed)

    # ── Unverify ──────────────────────────────────────────────────────

    @app_commands.command(name="unverify", description="Remove verification, revoke agreement, remove role")
    @app_commands.checks.has_permissions(administrator=True)
    async def unverify(self, interaction: discord.Interaction, user: discord.User) -> None:
        await interaction.response.defer(ephemeral=True)

        db = self.bot.database
        config = self.bot.app_config
        storage = self.bot.storage_manager

        # Remove role
        member = interaction.guild.get_member(user.id)
        if member:
            role = discord.utils.get(interaction.guild.roles, name=config.verified_role)
            if role and role in member.roles:
                try:
                    await member.remove_roles(role, reason="AgeGate unverify")
                except discord.Forbidden:
                    pass

        # Revoke agreement
        await db.revoke_agreement(user.id)
        # Remove guild record
        await db.remove_guild_member(user.id, interaction.guild.id)
        # Delete temp
        verification = await db.get_verification(user.id)
        if verification:
            storage.delete(verification["verification_id"])

        await db.audit(
            "USER_UNVERIFIED",
            user.id,
            interaction.guild.id,
            "Role removed, agreement revoked, guild record removed",
            actor_id=interaction.user.id,
        )

        embed = discord.Embed(
            title="\U0001f513 User Unverified",
            description=f"{user.mention} has been unverified in this server.",
            color=0xFEE75C,
        )
        await interaction.followup.send(embed=embed)

    # ── Force Purge Expired ───────────────────────────────────────────

    @app_commands.command(name="force-purge", description="Manually trigger cleanup of expired temp records")
    @app_commands.checks.has_permissions(administrator=True)
    async def force_purge(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        storage = self.bot.storage_manager
        count = storage.purge_expired()

        await self.bot.database.audit(
            "MANUAL_PURGE",
            guild_id=interaction.guild.id,
            details=f"Purged {count} expired records",
            actor_id=interaction.user.id,
        )

        await interaction.followup.send(
            f"\U0001f9f9 Purged **{count}** expired temporary records."
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
