#!/usr/bin/env python3
"""
Diagnostic CLI Tool for Testing AI Provider API Communication
Tests provider communication against saved API keys in the SQLite database.
Detects authentication errors, model compatibility issues, quota/rate-limits (429),
and prints formatted reset information.
"""

import sys
import os
import asyncio

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.database.models import get_db, ProviderAccount
from backend.providers.fallback_queue import FallbackQueueManager
from backend.providers.base import ChatMessage
from backend.security.manager import security_manager
from backend.providers.openai_provider import OpenAICompatibleProvider
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.gemini_provider import GeminiProvider


async def test_all_provider_accounts():
    print("=" * 65)
    print("AI Provider API Diagnostic & Debugging Tool")
    print("=" * 65)

    queue_mgr = FallbackQueueManager()

    db_gen = get_db()
    db = next(db_gen)
    try:
        accounts = (
            db.query(ProviderAccount)
            .order_by(ProviderAccount.priority_order.asc())
            .all()
        )

        if not accounts:
            print("[!] No provider accounts found in the database.")
            print("    Please add accounts via the WebUI Settings -> Global Fallback Queue.")
            return

        print(f"[*] Found {len(accounts)} configured account(s) in the database:\n")

        for idx, acct in enumerate(accounts, 1):
            key_preview = "configured" if acct.encrypted_api_key else "missing"
            print(f"[{idx}] {acct.label} ({acct.provider_name})")
            print(f"    - ID: {acct.id}")
            print(f"    - Priority: #{acct.priority_order}")
            print(f"    - Model: {acct.default_model or '(provider default)'}")
            print(f"    - Base URL: {acct.base_url or '(standard)'}")
            print(f"    - API Key: {key_preview}")
            print(f"    - Status: {acct.status}")
            if acct.reset_at:
                print(f"    - Reset At: {acct.reset_at}")

            # Instantiate provider instance directly with decrypted account key
            api_key = None
            if acct.encrypted_api_key:
                try:
                    api_key = security_manager.decrypt_secret(acct.encrypted_api_key)
                except Exception as e:
                    print(f"    [-] Key Decryption Error: {e}")

            if not api_key:
                print("    [-] Skipped: No valid API key decrypted.")
                print("-" * 65)
                continue

            provider = None
            p_name = acct.provider_name.lower()
            if p_name == "openai":
                provider = OpenAICompatibleProvider(
                    api_key=api_key,
                    default_model=acct.default_model or "gpt-4o",
                    base_url=acct.base_url or "https://api.openai.com/v1"
                )
            elif p_name == "groq":
                provider = OpenAICompatibleProvider(
                    provider_name="groq",
                    api_key=api_key,
                    default_model=acct.default_model or "openai/gpt-oss-120b",
                    base_url=acct.base_url or "https://api.groq.com/openai/v1"
                )
            elif p_name == "anthropic":
                provider = AnthropicProvider(
                    api_key=api_key,
                    default_model=acct.default_model or "claude-3-5-sonnet-20241022",
                    base_url=acct.base_url or "https://api.anthropic.com/v1"
                )
            elif p_name == "gemini":
                provider = GeminiProvider(
                    api_key=api_key,
                    default_model=acct.default_model or "gemini-3.8-flash",
                    base_url=acct.base_url or "https://generativelanguage.googleapis.com/v1beta"
                )
            else:
                print(f"    [-] Unknown provider type: {p_name}")
                print("-" * 65)
                continue

            # Test connection
            print("    [*] Sending test ping ('What is 2+2? Answer in one word')...")
            try:
                test_messages = [ChatMessage(role="user", content="What is 2+2? Answer in one word")]
                response = await provider.chat_complete(test_messages)
                print(f"    [+] SUCCESS! Provider responded:")
                print(f"        \"{response.content.strip()}\"")
                print(f"        (Tokens used: prompt={response.usage.prompt_tokens}, completion={response.usage.completion_tokens})")
            except Exception as e:
                err_str = str(e)
                if "429" in err_str or "quota" in err_str.lower() or "RESOURCE_EXHAUSTED" in err_str:
                    print(f"    [-] RATE LIMIT / QUOTA EXCEEDED (429):")
                    print(f"        {err_str[:250]}... [truncated]")
                    reset_time = queue_mgr.parse_quota_reset_info(err_str)
                    if reset_time:
                        print(f"        -> Parsed Quota Reset Time: {reset_time}")
                elif "401" in err_str or "invalid" in err_str.lower() or "authentication" in err_str.lower():
                    print(f"    [-] AUTHENTICATION ERROR (Invalid Key):")
                    print(f"        {err_str}")
                else:
                    print(f"    [-] ERROR ({type(e).__name__}):")
                    print(f"        {err_str}")
            print("-" * 65)
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass


def main():
    asyncio.run(test_all_provider_accounts())


if __name__ == "__main__":
    main()
