import unittest
from mhlw_pharmaceutical_tables import amount, category_columns, monthly_role, series_version, source_format


class MhlwPharmaceuticalTablesTest(unittest.TestCase):
    def test_catalogue_variants_and_native_csv(self):
        self.assertEqual(monthly_role('3 第３表 医薬品薬効分類別用途区別生産・輸入金額'), 'production')
        self.assertEqual(monthly_role('4 第４表 医薬品薬効分類別用途区分別出荷・月末在庫金額'), 'shipments_stocks')
        self.assertIsNone(monthly_role('5 第５表 医療機器都道府県別生産・輸入・出荷・月末在庫金額'))
        self.assertEqual(source_format(' CSV '), 'csv')

    def test_measures_keep_stock_and_shipments_and_missing_values_separate(self):
        layout = [['番号', '薬効分類', '品目数', '出 荷', None, '12 月 末 在 庫'],
                  [None, '総 数', '300', '100,000', None, '－']]
        self.assertEqual(category_columns(layout, 'shipments_stocks'),
                         (1, {'shipments': 3, 'end_period_stocks': 5}))
        self.assertEqual(amount(layout[1][3]), 100000)
        self.assertIsNone(amount(layout[1][5]))
        self.assertEqual(amount('0'), 0)
        self.assertNotEqual(series_version('2018-12'), series_version('2019-01'))
