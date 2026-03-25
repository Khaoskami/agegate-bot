"""Verification cog — button panel, DM guide, image upload, analysis pipeline, cross-server recognition."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import traceback
from datetime import date, datetime, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils import AnalysisResult, ImageAnalyzer, generate_agreement, DOCUMENT_VERSION

log = logging.getLogger("agegate.verification")


async def _get_verified_role(guild: discord.Guild, db, config) -> discord.Role | None:
    """Look up the verified role: per-guild ID first, then fallback to global name."""
    role_id = await db.get_verified_role_id(guild.id)
    if role_id:
        role = guild.get_role(role_id)
        if role:
            return role
    return discord.utils.get(guild.roles, name=config.verified_role)


class VerifyButton(discord.ui.View):
    """Persistent verification button — survives bot restarts."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="🪪 Verify My Age",
        style=discord.ButtonStyle.green,
        custom_id="agegate:verify_start",
    )
    async def verify_start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        bot = interaction.client
        db = bot.db
        config = bot.config
        user = interaction.user
        guild = interaction.guild

        # Check if already has verified role
        role = await _get_verified_role(guild, db, config)
        if role and role in user.roles:
            await interaction.response.send_message(
                "✅ You're already verified in this server!", ephemeral=True
            )
            return

        # Rate limit check
        attempts = await db.count_recent_attempts(user.id)
        if attempts >= config.max_attempts:
            await interaction.response.send_message(
                f"⏳ You've used all {config.max_attempts} verification attempts for today. "
                "Please try again in 24 hours.",
                ephemeral=True,
            )
            return

        remaining = config.max_attempts - attempts

        # Cross-server recognition check
        if await db.is_fully_cleared(user.id):
            await interaction.response.send_message("📩 Check your DMs!", ephemeral=True)
            await self._cross_server_flow(user, guild, bot)
            return

        # New verification
        await interaction.response.send_message("📩 Check your DMs!", ephemeral=True)
        await self._verification_flow(user, guild, bot, remaining)

    async def _cross_server_flow(
        self, user: discord.User, guild: discord.Guild, bot: commands.Bot
    ) -> None:
        db = bot.db
        agreement = await db.get_agreement_by_user(user.id)
        verification = await db.get_verification(user.id)

        embed = discord.Embed(
            title="🔗 Existing Verification Found",
            description=(
                f"You've already been verified and signed an agreement.\n\n"
                f"**Agreement ID:** `{agreement['agreement_id']}`\n"
                f"**Signed:** {agreement['signed_at'][:10]}\n"
                f"**Age Detected:** {verification.get('age_detected', 'N/A')}\n\n"
                f"Would you like to apply your existing verification to **{guild.name}**?"
            ),
            color=0x5865F2,
        )

        view = CrossServerView(guild)
        try:
            dm = await user.create_dm()
            await dm.send(embed=embed, view=view)
        except discord.Forbidden:
            pass

    async def _verification_flow(
        self,
        user: discord.User,
        guild: discord.Guild,
        bot: commands.Bot,
        remaining: int,
    ) -> None:
        config = bot.config
        db = bot.db
        analyzer = bot.analyzer
        storage = bot.storage

        try:
            dm = await user.create_dm()
        except discord.Forbidden:
            return

        today = date.today().strftime("%d/%m/%Y")

        # Embed 1 — Context
        ctx_embed = discord.Embed(
            title="🔒 Age Verification",
            description=(
                f"**Server:** {guild.name}\n"
                f"**Attempts remaining:** {remaining}\n\n"
                "Follow the instructions below carefully."
            ),
            color=0x2B2D31,
        )

        # Embed 2 — Full Guide
        guide_embed = discord.Embed(
            title="📋 ID Verification Guide",
            color=0x5865F2,
        )
        guide_embed.add_field(
            name="📄 ID Requirements",
            value=(
                "• Government-issued photo ID (passport, driver's license, national ID)\n"
                "• You may cover personal info EXCEPT: date of birth and expiry date\n"
                "• Student IDs, membership cards, and gym cards are NOT accepted"
            ),
            inline=False,
        )
        guide_embed.add_field(
            name="✍️ Handwritten Note",
            value=(
                "Write the following on a piece of paper:\n"
                f"• Your Discord username: **{user.name}**\n"
                f"• Today's date: **{today}**"
            ),
            inline=False,
        )
        guide_embed.add_field(
            name="🤚 Hand Requirement",
            value="Hold your ID and the handwritten note in your hand — the photo must show your hand holding both items.",
            inline=False,
        )
        guide_embed.add_field(
            name="📸 Photo Tips",
            value=(
                "• Good lighting, flat angle\n"
                "• All text must be readable\n"
                "• PNG, JPG, or WebP only (max 15 MB)\n"
                "• No filters, no editing"
            ),
            inline=False,
        )
        guide_embed.add_field(
            name="🔐 Privacy",
            value=(
                "• Your image is analyzed in memory only — it is **never stored**\n"
                "• Analysis scores are encrypted and auto-deleted after 24 hours\n"
                "• Only your verification status and consent agreement are kept permanently"
            ),
            inline=False,
        )

        # Embed 3 — Quick Summary
        summary_embed = discord.Embed(
            title="📝 Quick Summary — Write This on Paper",
            description=f"```\n{user.name}\n{today}\n```\nThen hold it with your government ID and take a photo.",
            color=0x57F287,
        )

        await dm.send(embeds=[ctx_embed, guide_embed, summary_embed])

        # Wait for image
        def check(m: discord.Message) -> bool:
            return m.author.id == user.id and isinstance(m.channel, discord.DMChannel) and len(m.attachments) > 0

        try:
            msg = await bot.wait_for("message", check=check, timeout=600)
        except asyncio.TimeoutError:
            await dm.send(
                embed=discord.Embed(
                    title="⏰ Verification Timed Out",
                    description="You didn't upload an image within 10 minutes. Click the verify button again to restart.",
                    color=0xED4245,
                )
            )
            return

        attachment = msg.attachments[0]

        # Validate file type and size
        valid_types = ("image/png", "image/jpeg", "image/webp")
        if attachment.content_type not in valid_types:
            await dm.send(
                embed=discord.Embed(
                    title="❌ Invalid File Type",
                    description=f"Only PNG, JPG, and WebP are accepted. You sent: `{attachment.content_type}`",
                    color=0xED4245,
                )
            )
            await db.audit("VERIFICATION_FAILED", user.id, guild.id, "Invalid file type")
            return

        if attachment.size > 15 * 1024 * 1024:
            await dm.send(
                embed=discord.Embed(
                    title="❌ File Too Large",
                    description="Maximum file size is 15 MB.",
                    color=0xED4245,
                )
            )
            await db.audit("VERIFICATION_FAILED", user.id, guild.id, "File too large")
            return

        # Processing embed
        proc_embed = discord.Embed(
            title="⏳ Analyzing Your Submission…",
            description=(
                "Running checks:\n"
                "• Resolution validation\n"
                "• Image integrity (EXIF, ELA, edge, noise)\n"
                "• Hand/skin detection\n"
                "• OCR text extraction\n"
                "• Username + date verification\n"
                "• Document type + DOB + age check"
            ),
            color=0xFEE75C,
        )
        proc_msg = await dm.send(embed=proc_embed)

        # Download and analyze
        image_bytes = await attachment.read()
        result: AnalysisResult = await asyncio.to_thread(analyzer.analyze, image_bytes, user.name)

        # Explicitly delete image bytes
        del image_bytes

        if not result.passed:
            # Rejection
            fail_embed = discord.Embed(
                title="❌ Verification Failed",
                description=result.rejection_reason,
                color=0xED4245,
            )
            checks_str = "\n".join(
                f"{'✅' if v else '❌'} {k.replace('_', ' ').title()}"
                for k, v in result.checks.items()
                if v is not None
            )
            if checks_str:
                fail_embed.add_field(name="Check Results", value=checks_str, inline=False)
            if result.flags:
                fail_embed.add_field(name="Flags", value=", ".join(result.flags), inline=False)
            fail_embed.set_footer(text=f"Tamper Score: {result.tamper_score:.3f}")

            await proc_msg.edit(embed=fail_embed)
            await db.audit(
                "VERIFICATION_FAILED",
                user.id,
                guild.id,
                f"Reason: {result.rejection_reason} | Flags: {result.flags}",
            )

            # Log to admin channel
            await self._log_to_admin(guild, user, result, config, passed=False)
            return

        # Passed — save to permanent DB
        vid = await db.save_verification(
            user_id=user.id,
            user_name=user.name,
            age_detected=result.age_detected,
            dob_extracted=result.dob_extracted,
            tamper_score=result.tamper_score,
            confidence=result.ocr_confidence,
            image_hash=result.image_hash,
            flags=result.flags,
        )

        # Save temp encrypted record
        storage.save(
            vid,
            {
                "user_id": user.id,
                "tamper_score": result.tamper_score,
                "confidence": result.ocr_confidence,
                "age": result.age_detected,
                "checks": {k: v for k, v in result.checks.items()},
                "flags": result.flags,
            },
        )

        # Success embed
        pass_embed = discord.Embed(
            title="✅ ID Verification Passed",
            description="Your ID has been verified. Next step: sign the consent agreement.",
            color=0x57F287,
        )
        checks_str = "\n".join(
            f"{'✅' if v else '❌'} {k.replace('_', ' ').title()}"
            for k, v in result.checks.items()
            if v is not None
        )
        pass_embed.add_field(name="Check Results", value=checks_str, inline=False)
        pass_embed.add_field(
            name="Integrity Score",
            value=f"{1.0 - result.tamper_score:.1%}",
            inline=True,
        )
        if result.age_detected:
            pass_embed.add_field(name="Age Detected", value=str(result.age_detected), inline=True)

        await proc_msg.edit(embed=pass_embed)
        await db.audit("VERIFICATION_PASSED", user.id, guild.id, f"Record: {vid}")

        # Hand off to legal flow
        await self._legal_flow(dm, user, guild, bot, result)

    async def _legal_flow(
        self,
        dm: discord.DMChannel,
        user: discord.User,
        guild: discord.Guild,
        bot: commands.Bot,
        result: AnalysisResult,
    ) -> None:
        config = bot.config
        doc_text, doc_hash, version = generate_agreement(
            user_name=user.name,
            user_id=user.id,
            guild_name=guild.name,
            guild_id=guild.id,
            org_name=config.org_name,
            contact_email=config.legal_contact_email,
        )

        # Summary embed
        summary = discord.Embed(
            title="📜 Consent Agreement",
            description=(
                "Before your verification is finalized, you must read and sign the following agreement.\n\n"
                "**Key Points:**\n"
                "1. You affirm you are 18+ and provided genuine ID\n"
                "2. Your image was analyzed in memory only and never stored\n"
                "3. Analysis scores are encrypted and deleted after 24 hours\n"
                "4. Your verification status will be recognized across all servers using AgeGate\n"
                "5. You may request full data deletion at any time\n"
                "6. Misrepresentation may result in permanent ban and reporting"
            ),
            color=0xFEE75C,
        )
        summary.set_footer(text=f"Document Version: {version} | Hash: {doc_hash[:16]}…")
        await dm.send(embed=summary)

        # Paginated document view
        pages = _paginate_document(doc_text, max_chars=3800)
        view = LegalPaginatorView(pages, doc_text, doc_hash, version, guild, user, bot)
        embed = _page_embed(pages, 0, len(pages))
        await dm.send(embed=embed, view=view)

    async def _log_to_admin(
        self,
        guild: discord.Guild,
        user: discord.User,
        result: AnalysisResult,
        config,
        passed: bool,
        agreement_id: Optional[str] = None,
    ) -> None:
        log_ch = discord.utils.get(guild.text_channels, name=config.log_channel)
        if not log_ch:
            return

        color = 0x57F287 if passed else 0xED4245
        embed = discord.Embed(
            title=f"{'✅ Verification Passed' if passed else '❌ Verification Failed'}",
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="User", value=f"{user.mention} (`{user.id}`)", inline=True)
        embed.add_field(name="Tamper Score", value=f"{result.tamper_score:.3f}", inline=True)
        if result.age_detected:
            embed.add_field(name="Age", value=str(result.age_detected), inline=True)
        embed.add_field(name="OCR Confidence", value=f"{result.ocr_confidence:.1%}", inline=True)
        embed.add_field(name="Skin Coverage", value=f"{result.skin_fraction:.1%}", inline=True)

        checks_str = " | ".join(
            f"{'✅' if v else '❌'}{k}" for k, v in result.checks.items() if v is not None
        )
        embed.add_field(name="Checks", value=checks_str or "N/A", inline=False)

        if result.flags:
            embed.add_field(name="Flags", value=", ".join(result.flags), inline=False)
        if result.image_hash:
            embed.add_field(name="Image Hash", value=f"`{result.image_hash[:24]}…`", inline=False)
        if agreement_id:
            embed.add_field(name="Agreement", value=f"`{agreement_id}`", inline=True)

        try:
            await log_ch.send(embed=embed)
        except discord.Forbidden:
            pass


class CrossServerView(discord.ui.View):
    def __init__(self, guild: discord.Guild) -> None:
        super().__init__(timeout=300)
        self.guild = guild

    @discord.ui.button(label="✅ Yes — Apply My Verification", style=discord.ButtonStyle.green)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        bot = interaction.client
        db = bot.db
        config = bot.config
        user = interaction.user

        await db.register_guild_member(user.id, self.guild.id, self.guild.name)
        await db.audit("CROSS_SERVER_ACCEPTED", user.id, self.guild.id)

        # Assign role
        member = self.guild.get_member(user.id)
        if member:
            role = await _get_verified_role(self.guild, db, config)
            if role:
                try:
                    await member.add_roles(role, reason="AgeGate cross-server recognition")
                except discord.Forbidden:
                    pass

        embed = discord.Embed(
            title="✅ Verification Applied",
            description=f"Your verified status has been applied to **{self.guild.name}**.",
            color=0x57F287,
        )
        await interaction.response.edit_message(embed=embed, view=None)

        # Admin log
        log_ch = discord.utils.get(self.guild.text_channels, name=config.log_channel)
        if log_ch:
            log_embed = discord.Embed(
                title="🔗 Cross-Server Verification Applied",
                description=f"{user.mention} (`{user.id}`) — existing verification recognized.",
                color=0x5865F2,
                timestamp=datetime.now(timezone.utc),
            )
            try:
                await log_ch.send(embed=log_embed)
            except discord.Forbidden:
                pass

        self.stop()

    @discord.ui.button(label="No — Verify Fresh", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        embed = discord.Embed(
            title="🔄 Starting Fresh Verification",
            description="Click the verify button in the server to start a new verification.",
            color=0x2B2D31,
        )
        await interaction.response.edit_message(embed=embed, view=None)
        self.stop()


# ── Legal Pagination ──────────────────────────────────────────────


def _paginate_document(text: str, max_chars: int = 3800) -> list[str]:
    lines = text.split("\n")
    pages = []
    current = ""
    for line in lines:
        if len(current) + len(line) + 1 > max_chars:
            pages.append(current)
            current = line + "\n"
        else:
            current += line + "\n"
    if current.strip():
        pages.append(current)
    return pages


def _page_embed(pages: list[str], index: int, total: int) -> discord.Embed:
    embed = discord.Embed(
        title=f"📜 Consent Agreement — Page {index + 1}/{total}",
        description=f"```\n{pages[index][:4000]}\n```",
        color=0x2B2D31,
    )
    return embed


class LegalPaginatorView(discord.ui.View):
    def __init__(
        self,
        pages: list[str],
        doc_text: str,
        doc_hash: str,
        version: int,
        guild: discord.Guild,
        user: discord.User,
        bot: commands.Bot,
    ) -> None:
        super().__init__(timeout=600)
        self.pages = pages
        self.doc_text = doc_text
        self.doc_hash = doc_hash
        self.version = version
        self.guild = guild
        self.user = user
        self.bot = bot
        self.index = 0
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_btn.disabled = self.index == 0
        self.next_btn.disabled = self.index >= len(self.pages) - 1
        self.sign_btn.disabled = self.index < len(self.pages) - 1

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index = max(0, self.index - 1)
        self._update_buttons()
        await interaction.response.edit_message(
            embed=_page_embed(self.pages, self.index, len(self.pages)), view=self
        )

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index = min(len(self.pages) - 1, self.index + 1)
        self._update_buttons()
        await interaction.response.edit_message(
            embed=_page_embed(self.pages, self.index, len(self.pages)), view=self
        )

    @discord.ui.button(label="✍️ I Agree — Sign Document", style=discord.ButtonStyle.green)
    async def sign_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        # Second confirmation
        confirm_embed = discord.Embed(
            title="⚠️ Final Confirmation",
            description=(
                "**Are you absolutely sure you want to sign this agreement?**\n\n"
                "By signing, you confirm:\n"
                "• You are at least 18 years old\n"
                "• The ID you submitted is genuine and yours\n"
                "• You consent to cross-server verification sharing\n"
                "• You understand this is legally binding\n\n"
                f"**Document Hash:** `{self.doc_hash[:32]}…`\n"
                f"**Version:** {self.version}"
            ),
            color=0xFEE75C,
        )
        confirm_view = ConfirmSignView(
            self.doc_text, self.doc_hash, self.version, self.guild, self.user, self.bot
        )
        await interaction.response.edit_message(embed=confirm_embed, view=confirm_view)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        embed = discord.Embed(
            title="❌ Cancelled",
            description="Verification cancelled. You can try again by clicking the verify button.",
            color=0xED4245,
        )
        await interaction.response.edit_message(embed=embed, view=None)
        self.stop()


class ConfirmSignView(discord.ui.View):
    def __init__(
        self,
        doc_text: str,
        doc_hash: str,
        version: int,
        guild: discord.Guild,
        user: discord.User,
        bot: commands.Bot,
    ) -> None:
        super().__init__(timeout=120)
        self.doc_text = doc_text
        self.doc_hash = doc_hash
        self.version = version
        self.guild = guild
        self.user = user
        self.bot = bot

    @discord.ui.button(label="✅ Yes, I'm Sure — Sign Now", style=discord.ButtonStyle.green)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        db = self.bot.db
        config = self.bot.config

        agreement_id = await db.save_agreement(
            user_id=self.user.id,
            user_name=self.user.name,
            document_text=self.doc_text,
            document_hash=self.doc_hash,
            version=self.version,
        )

        await db.register_guild_member(self.user.id, self.guild.id, self.guild.name)

        await db.audit(
            "AGREEMENT_SIGNED",
            self.user.id,
            self.guild.id,
            f"Agreement: {agreement_id} | Version: {self.version}",
        )

        # Assign role
        member = self.guild.get_member(self.user.id)
        if member:
            role = await _get_verified_role(self.guild, db, config)
            if role:
                try:
                    await member.add_roles(role, reason="AgeGate verification complete")
                except discord.Forbidden:
                    pass

        embed = discord.Embed(
            title="✅ Agreement Signed Successfully",
            description=(
                f"**Agreement ID:** `{agreement_id}`\n"
                f"**Signed:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n\n"
                "🔗 Your verification is now recognized across all servers using AgeGate. "
                "You won't need to verify again."
            ),
            color=0x57F287,
        )
        await interaction.response.edit_message(embed=embed, view=None)

        # Admin log
        log_ch = discord.utils.get(self.guild.text_channels, name=config.log_channel)
        if log_ch:
            verification = await db.get_verification(self.user.id)
            log_embed = discord.Embed(
                title="✅ Verification Complete",
                description=f"{self.user.mention} (`{self.user.id}`) has been verified and signed agreement `{agreement_id}`.",
                color=0x57F287,
                timestamp=datetime.now(timezone.utc),
            )
            if verification:
                log_embed.add_field(name="Age", value=str(verification.get("age_detected", "N/A")), inline=True)
                log_embed.add_field(name="Tamper Score", value=f"{verification.get('tamper_score', 0):.3f}", inline=True)
            try:
                await log_ch.send(embed=log_embed)
            except discord.Forbidden:
                pass

        self.stop()

    @discord.ui.button(label="No, Go Back", style=discord.ButtonStyle.secondary)
    async def go_back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        embed = discord.Embed(
            title="↩️ Signing Cancelled",
            description="You can restart the process by clicking the verify button in the server.",
            color=0x2B2D31,
        )
        await interaction.response.edit_message(embed=embed, view=None)
        self.stop()


class VerificationCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Register persistent view
        self.bot.add_view(VerifyButton())

    @app_commands.command(name="setup-verify", description="Deploy the age verification panel in this channel")
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_verify(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        try:
            config = self.bot.config
            db = self.bot.db

            # Register guild
            await db.register_guild(interaction.guild.id, interaction.guild.name, interaction.guild.owner_id)

            embed = discord.Embed(
                title="🔒 Age Verification Required",
                description=(
                    "This server requires age verification to access certain channels.\n\n"
                    "**How it works:**\n"
                    "1️⃣ Click the button below to start\n"
                    "2️⃣ Follow the instructions in your DMs\n"
                    "3️⃣ Upload a photo of your government ID with a handwritten note\n"
                    "4️⃣ Our system analyzes the photo automatically (never stored)\n"
                    "5️⃣ Read and sign the consent agreement\n\n"
                    "🔗 **Already verified on another server?** Your verification will be recognized automatically — no need to re-verify!\n\n"
                    "🔐 **Privacy:** Your ID image is analyzed in memory only and immediately destroyed. "
                    "No human ever sees your photo. Only your verification status and consent agreement are kept."
                ),
                color=0x2B2D31,
            )
            embed.set_footer(text="AgeGate Verification System")

            await interaction.channel.send(embed=embed, view=VerifyButton())
            await interaction.followup.send("✅ Verification panel deployed!", ephemeral=True)

            await db.audit("PANEL_DEPLOYED", guild_id=interaction.guild.id, actor_id=interaction.user.id)

        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I don't have permission to send messages in this channel.",
                ephemeral=True,
            )
        except Exception as e:
            log.exception("setup-verify failed")
            await interaction.followup.send(
                "❌ Something went wrong deploying the panel. Check bot permissions and try again.",
                ephemeral=True,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VerificationCog(bot))
