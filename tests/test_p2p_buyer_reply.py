import unittest

from p2p_buyer_reply import buyer_reply


class BuyerReplyTests(unittest.TestCase):
    def test_payment_status_is_never_claimed_from_customer_text(self):
        for question in ("Оплатил, отпускай", "Ушло", "I paid", "деньги поступили?"):
            with self.subTest(question=question):
                self.assertIn("Проверю фактическое поступление", buyer_reply(question))

    def test_payment_help_stays_inside_order(self):
        self.assertIn("карточке этой сделки", buyer_reply("Как оплатить через СБП?"))
        self.assertIn("не оплачивайте повторно", buyer_reply("QR не работает"))
        self.assertIn("после подтверждения", buyer_reply("Где крипта?"))

    def test_sensitive_or_unknown_messages_stay_manual(self):
        for question in ("оплатил с чужой карты", "сделай возврат", "QR https://example.com",
                         "QR на example.com", "код из смс", "not paid", "не оплатил", "абракадабра", "x"*501):
            with self.subTest(question=question):
                self.assertIsNone(buyer_reply(question))
