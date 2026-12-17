"""Offline price regressions. The seven abbreviated examples came from the live run."""
import unittest

import bot
import money


class SpeechPrices(unittest.TestCase):
    def test_synthetic_scripts(self):
        for text, expected in [
            ("кофе четыре рубля", 400),
            ("батон два рубля двадцать копеек", 220),
            ("такси пятнадцать рублей", 1500),
            ("пакет пятьдесят копеек", 50),
            ("молоко три рубля семьдесят пять копеек", 375),
            ("метро один рубль", 100),
            ("аптека сорок два рубля", 4200),
            ("ужин двадцать девять рублей девяносто копеек", 2990),
            ("чай пять рублей", 500),
            ("бензин сто двадцать рублей", 12000),
            ("обед двенадцать рублей", 1200),
            ("автобус один рубль пять копеек", 105),
            ("продукты восемьдесят три рубля", 8300),
            ("пицца тридцать рублей", 3000),
            ("хлеб два рубля", 200),
            ("кофе четыре рубля пятьдесят копеек", 450),
            ("такси восемь рублей", 800),
            ("аптека девятнадцать рублей", 1900),
            ("батон три рубля десять копеек", 310),
            ("ужин двадцать один рубль", 2100),
        ]:
            with self.subTest(text=text):
                self.assertEqual(money.minor(bot.operation_amount(bot.normalize_voice_amount(text))), expected)

    def test_abbreviated_speechkit_results(self):
        for text, expected in [
            ("Батон 2 р 20 к", 220),
            ("Пакет 50 к", 50),
            ("Молоко 3 р 75 к", 375),
            ("Ужин 29 р 90 к", 2990),
            ("Автобус 1 р 5 к", 105),
            ("Кофе 4 р 50 к", 450),
            ("Батон 3 р 10 к", 310),
            ("Молоко 3р.75к.", 375),
            ("Кофе 4 р.", 400),
        ]:
            with self.subTest(text=text):
                self.assertEqual(money.minor(bot.operation_amount(bot.normalize_voice_amount(text))), expected)

    def test_do_not_guess(self):
        self.assertIsNone(bot.operation_amount("куртка 50к"))
        self.assertEqual(bot.operation_amount("пакет 50 копеек"), .50)
        self.assertFalse(bot.normalize_voice_amount("чай 1 р 120 к"))
        self.assertFalse(bot.normalize_voice_amount("чай 55 р 5"))
        self.assertFalse(bot.operation_amount(bot.normalize_voice_amount("чай 2 р 5 к батон 3 р")))
