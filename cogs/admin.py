"""Admin cog — server management commands for AgeGate."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from cogs.verification import _get_verified_role


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ── API Key Management ────────────────────────────────────────────

    @app_commands.command(name="get-api-key", description="Get your server's dashboard API key")
    @app_commands.checks.has_permissions(administrator=True)
    async def get_api_key(self, interaction: discord.Interaction) -> None:
        db = self.bot.db
        settings = await db.get_guild_settings(interaction.guild.id)
        if not settings:
            api_key = await db.register_guild(
                interaction.guild.id, interaction.guild.name, interaction.guild.owner_id
            )
        else:
            api_key = settings["api_key"]

        base_url = self.bot.config.web_base_url
        embed = discord.Embed(
            title="🔑 Dashboard API Key",
            description=(
                f"**Your API Key:**\n```\n{api_key}\n```\n"
                f"**Dashboard URL:** {base_url}\n\n"
                "Use this key to log into the web dashboard and access the JSON API.\n"
                "⚠️ Keep this key secret — anyone with it can access your server's verification data."
            ),
            color=0x5865F2,
        )
        embed.set_footer(text="Use /regen-api-key to rotate this key")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="regen-api-key", description="Rotate your server's API key (invalidates the old one)")
    @app_commands.checks.has_permissions(administrator=True)
    async def regen_api_key(self, interaction: discord.Interaction) -> None:
        db = self.bot.db
        new_key = await db.rotate_api_key(interaction.guild.id)
        await db.audit("API_KEY_ROTATED", guild_id=interaction.guild.id, actor_id=interaction.user.id)

        embed = discord.Embed(
            title="🔄 API Key Rotated",
            description=f"**New API Key:**\n```\n{new_key}\n```\n⚠️ The old key is now invalid.",
            color=0x57F287,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── User Status ───────────────────────────────────────────────────

    @app_commands.command(name="verify-status", description="Check a user's verification status")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def verify_status(self, interaction: discord.Interaction, user: discord.User) -> None:
        db = self.bot.db
        verification = await db.get_verification(user.id)
        agreement = await db.get_agreement_by_user(user.id)
        guilds = await db.get_user_guilds(user.id)

        embed = discord.Embed(
            title=f"📋 Status: {user.name}",
            color=0x5865F2,
        )
        embed.add_field(name="User ID", value=f"`{user.id}`", inline=True)

        if verification:
            embed.add_field(name="Verified", value="✅ Yes", inline=True)
            embed.add_field(name="Age", value=str(verification.get("age_detected", "N/A")), inline=True)
            embed.add_field(name="Tamper Score", value=f"{verification.get('tamper_score', 0):.3f}", inline=True)
            embed.add_field(name="OCR Confidence", value=f"{verification.get('confidence', 0):.1%}", inline=True)
            embed.add_field(name="Verified At", value=verification["verified_at"][:10], inline=True)
        else:
            embed.add_field(name="Verified", value="❌ No", inline=True)

        if agreement:
            status = "🟢 Active" if not agreement.get("revoked") else "🔴 Revoked"
            embed.add_field(name="Agreement", value=f"`{agreement['agreement_id']}` — {status}", inline=False)
            embed.add_field(name="Signed", value=agreement["signed_at"][:10], inline=True)
            embed.add_field(name="Version", value=str(agreement.get("version", 1)), inline=True)
        else:
            embed.add_field(name="Agreement", value="❌ Not signed", inline=False)

        if guilds:
            guild_list = ", ".join(g["guild_name"] for g in guilds[:10])
            embed.add_field(name=f"Servers ({len(guilds)})", value=guild_list, inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Statistics ────────────────────────────────────────────────────

    @app_commands.command(name="verify-stats", description="View verification statistics")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def verify_stats(self, interaction: discord.Interaction) -> None:
        db = self.bot.db
        guild_stats = await db.get_guild_stats(interaction.guild.id)
        global_stats = await db.get_global_stats()

        embed = discord.Embed(title="📊 Verification Statistics", color=0x5865F2)
        embed.add_field(
            name=f"📍 {interaction.guild.name}",
            value=(
                f"Verified Members: **{guild_stats['total_verified']}**\n"
                f"With Agreement: **{guild_stats['with_agreement']}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="🌐 Global",
            value=(
                f"Total Verifications: **{global_stats['total_verifications']}**\n"
                f"Active Agreements: **{global_stats['total_agreements']}**\n"
                f"Connected Servers: **{global_stats['total_guilds']}**"
            ),
            inline=True,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── View Agreement ────────────────────────────────────────────────

    @app_commands.command(name="view-agreement", description="View a user's agreement summary")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def view_agreement(self, interaction: discord.Interaction, user: discord.User) -> None:
        db = self.bot.db
        agreement = await db.get_agreement_by_user(user.id)
        if not agreement:
            await interaction.response.send_message("❌ No agreement found for this user.", ephemeral=True)
            return

        status = "🟢 Active" if not agreement.get("revoked") else "🔴 Revoked"
        embed = discord.Embed(
            title=f"📜 Agreement: {user.name}",
            color=0x57F287 if not agreement.get("revoked") else 0xED4245,
        )
        embed.add_field(name="Agreement ID", value=f"`{agreement['agreement_id']}`", inline=True)
        embed.add_field(name="Status", value=status, inline=True)
        embed.add_field(name="Version", value=str(agreement.get("version", 1)), inline=True)
        embed.add_field(name="Signed At", value=agreement["signed_at"][:19], inline=True)
        embed.add_field(name="Hash", value=f"`{agreement['document_hash'][:24]}…`", inline=False)

        if agreement.get("revoked"):
            embed.add_field(name="Revoked At", value=agreement.get("revoked_at", "N/A")[:19], inline=True)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Audit Log ─────────────────────────────────────────────────────

    @app_commands.command(name="audit-log", description="View recent audit log entries")
    @app_commands.checks.has_permissions(administrator=True)
    async def audit_log(self, interaction: discord.Interaction) -> None:
        db = self.bot.db
        entries = await db.get_audit_log(guild_id=interaction.guild.id, limit=15)

        if not entries:
            await interaction.response.send_message("📋 No audit entries found.", ephemeral=True)
            return

        lines = []
        for e in entries:
            ts = e["timestamp"][:16]
            uid = e.get("user_id", "—")
            lines.append(f"`{ts}` **{e['action']}** — User: `{uid}`")
            if e.get("details"):
                lines.append(f"  ↳ {e['details'][:100]}")

        embed = discord.Embed(
            title=f"📋 Audit Log — {interaction.guild.name}",
            description="\n".join(lines)[:4000],
            color=0x2B2D31,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Purge User (GDPR) ────────────────────────────────────────────

    @app_commands.command(name="purge-user", description="GDPR: Delete ALL data for a user")
    @app_commands.checks.has_permissions(administrator=True)
    async def purge_user(self, interaction: discord.Interaction, user: discord.User) -> None:
        db = self.bot.db
        storage = self.bot.storage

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
            title="🗑️ User Data Purged",
            description=(
                f"All data for {user.mention} (`{user.id}`) has been deleted:\n"
                "• Verification record\n"
                "• Signed agreement\n"
                "• Guild membership records\n"
                "• Temporary encrypted records"
            ),
            color=0xED4245,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Unverify ──────────────────────────────────────────────────────

    @app_commands.command(name="unverify", description="Remove verification, revoke agreement, remove role")
    @app_commands.checks.has_permissions(administrator=True)
    async def unverify(self, interaction: discord.Interaction, user: discord.User) -> None:
        db = self.bot.db
        config = self.bot.config
        storage = self.bot.storage

        # Remove role
        member = interaction.guild.get_member(user.id)
        if member:
            role = await _get_verified_role(interaction.guild, db, config)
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
            title="🔓 User Unverified",
            description=f"{user.mention} has been unverified in this server.",
            color=0xFEE75C,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Force Purge Expired ───────────────────────────────────────────

    @app_commands.command(name="force-purge", description="Manually trigger cleanup of expired temp records")
    @app_commands.checks.has_permissions(administrator=True)
    async def force_purge(self, interaction: discord.Interaction) -> None:
        storage = self.bot.storage
        count = storage.purge_expired()

        await self.bot.db.audit(
            "MANUAL_PURGE",
            guild_id=interaction.guild.id,
            details=f"Purged {count} expired records",
            actor_id=interaction.user.id,
        )

        await interaction.response.send_message(
            f"🧹 Purged **{count}** expired temporary records.", ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
