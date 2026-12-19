import os
import unittest
from unittest.mock import AsyncMock, patch
import bot


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_route(self):
        relay = "https://money-wealth.example.workers.dev/webhook"
        direct = "https://money-wealth.onrender.com"
        for value, expected in [(relay, relay), ("", direct + "/webhook"),
                                (relay + "@example.org", direct + "/webhook")]:
            client = AsyncMock()
            info = client.get_webhook_info.return_value
            info.url, info.last_error_message, info.pending_update_count = expected, None, 0
            with patch.dict(os.environ, TELEGRAM_RELAY_URL=value), patch.multiple(
                    bot, USE_POSTGRES=True, WEBHOOK_URL=direct):
                await bot.configure_webhook(client)
            call = client.set_webhook.await_args
            self.assertEqual(call.args[0], expected)
            self.assertFalse(call.kwargs["drop_pending_updates"])
            self.assertEqual(call.kwargs["max_connections"], 1 if value == relay else 40)

    async def test_ack_after_accept(self):
        from types import SimpleNamespace
        intake = AsyncMock()
        request = SimpleNamespace(app={"ingress": intake}, json=AsyncMock(return_value={}),
                                  headers={"X-Telegram-Bot-Api-Secret-Token": bot.WEBHOOK_SECRET})
        for peer in (None, 42):
            intake.accept.return_value = peer
            response = await bot.telegram_webhook(request)
            self.assertEqual(response.headers["X-Inbox-Accepted"], "1")
        intake.accept.side_effect = bot.ingress.InvalidEnvelope()
        self.assertNotIn("X-Inbox-Accepted", (await bot.telegram_webhook(request)).headers)
