import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from fastapi.testclient import TestClient
from fastapi import FastAPI
from openpyxl import load_workbook

from app.api.local_pilot_invoice import pilot_invoice_router
from app.api.auth import router as auth
from app.services.local_catalog_candidates import CatalogCandidateIndex
from app.services.local_pilot_invoice import PRODUCT_KIND_QUESTION, PRODUCT_QUESTIONS, _positive_label, find_candidates, narrow_candidates
from tests.support_auth import login_admin, login_declarant


class CatalogCandidatesTests(unittest.TestCase):
    def test_part_replacement_must_not_borrow_the_replaced_objects_kind_or_material(self):
        base = ["94", "Мебель для сидения и ее части:", "части:"]
        index = CatalogCandidateIndex([
            ("9401910009", "прочие", base + ["из древесины:", "прочие"]),
            ("9401990009", "прочие", base + ["прочие:", "прочие"]),
        ], _positive_label)
        title = "Подголовник сиденья автомобиля"
        for material, code in (("из стали", "9401990009"), ("из дерева", "9401910009")):
            part = "отдельный " + material
            for good in (part + " для замены", "для замены, " + part,
                         part + " для замены штатного подголовника",
                         part + " для замены при техническом обслуживании легкового автомобиля М1"):
                with self.subTest(good=good):
                    matches, _, question = find_candidates(None, title, good, index)
                    self.assertIsNone(question)
                    self.assertEqual([r["code"] for r in matches], [code])
                    self.assertTrue(matches[0]["needs_branch"])
            for bad in ("для замены автомобиля", "для замены сидений", "для замены автомобильного сиденья",
                        "для замены легкового автомобиля M1", "для замены сиденья автомобиля",
                        "для замены при ремонте сиденья " + material,
                        "для замены при ремонте, для замены сиденья"):
                for name, answer in ((title, part + " " + bad), (title + " " + bad, part)):
                    with self.subTest(name=name, answer=answer):
                        matches, _, question = find_candidates(None, name, answer, index)
                        self.assertEqual(matches, [])
                        self.assertIn(question, PRODUCT_QUESTIONS)
            for name, answer in (("Подголовник", part + " для замены автомобиля"),
                                 (title, "отдельный для замены сиденья " + material),
                                 (title, "отдельный для замены при ремонте автомобиля " + material)):
                with self.subTest(name=name, answer=answer):
                    self.assertFalse(find_candidates(None, name, answer, index)[0])
            for different in ("отдельные деревянные сиденья для замены",
                              "отдельно, стальные сиденья для замены",
                              "отдельные сиденья автомобиля " + material + " для замены",
                              "отдельно, сидений легкового автомобиля " + material + " для замены",
                              "отдельно, автомобильного сиденья " + material + " для замены"):
                for name, answer in ((title, different), (title + ", " + different, "")):
                    with self.subTest(name=name, answer=answer):
                        matches, _, question = find_candidates(None, name, answer, index)
                        self.assertEqual(matches, [])
                        self.assertIn(question, PRODUCT_QUESTIONS)

    def test_separate_part_needs_a_complete_article_material_and_supply_before_branch(self):
        heading = "Мебель для сидения (кроме указанной в товарной позиции 9402), её части:"
        base = ["94", heading, "части:"]
        parts = [("9401910009", "прочие", base + ["из древесины:", "прочие"]),
                 ("9401990009", "прочие", base + ["прочие:", "прочие"])]
        index = CatalogCandidateIndex(parts, _positive_label)
        title = "Подголовник сиденья автомобиля"
        detail = "отдельный готовый подголовник из стали, для замены при ремонте легкового автомобиля M1"
        complete = "Новый отдельный подголовник сиденья легкового автомобиля M1 из стали для замены при ремонте"
        for name, answer, code in (
            (title, detail, "9401990009"), (complete, "", "9401990009"),
            ("Подголовники автомобильных сидений", "отдельные стальные для замены", "9401990009"),
            ("Подголовники сидений легкового автомобиля", "отдельные деревянные для замены", "9401910009"),
            ("Подголовник автомобильного сиденья из дерева", "отдельный, для замены при ремонте", "9401910009"),
            ("Подголовник сиденья автомобиля из стали", "поставляется отдельно, для замены", "9401990009"),
            ("Отдельный стальной подголовник автомобильного сиденья", "для замены", "9401990009"),
        ):
            with self.subTest(name=name, answer=answer):
                matches, limited, notice = find_candidates(None, name, answer, index)
                self.assertFalse(limited)
                self.assertIsNone(notice)
                self.assertEqual([r["code"] for r in matches], [code])
                self.assertTrue(matches[0]["needs_branch"])
                self.assertEqual(matches[0]["evidence"], [x for x in (name, answer) if x])
                pending, q = narrow_candidates(matches, [])
                self.assertIn("части:", q["options"][0]["label"])
                self.assertIn("промышленн", q["explanation"])
                selected, q = narrow_candidates(pending, [q["options"][0]["value"]])
                self.assertIsNone(q)
                self.assertEqual([r["code"] for r in selected], [code])
        for name in ("Опора подголовника", "Подголовник сиденья самолёта", "Подголовник кресла парикмахера",
                     "Чехол подголовника", "Каркас подголовника", "Комплект из сиденья и подголовника",
                     "Подголовник со стальными стержнями", "Крепление подголовника", "Встроенный подголовник",
                     "Подголовник из дерева", "Подголовник с обивкой из стали", "Подголовник с подушкой",
                     "Сиденье с подголовником", "Подголовник сиденья автомобиля и чехол"):
            with self.subTest(name=name):
                self.assertEqual(find_candidates(None, name, detail, index)[0], [])
        for answer in ("", "из стали", "отдельный для замены", "отдельный из стали", "9401990009",
                       "готовое сиденье для замены при ремонте", detail + " и для сборки", "не " + detail,
                       "стальная стойка для замены", "отдельный из стали для ремонта", "подушка из стали",
                       "отдельный из стали для промышленной сборки моторных транспортных средств товарной позиции 8703"):
            with self.subTest(answer=answer):
                matches, _, notice = find_candidates(None, title, answer, index)
                self.assertEqual(matches, [])
                self.assertIn(notice, PRODUCT_QUESTIONS)
        for changed in (base[:-1] + ["сиденья:"], base + ["прочие:"], ["94", "Прочие изделия", "части:"]):
            other = CatalogCandidateIndex([("9401990009", "прочие", changed + ["прочие:", "прочие"])], _positive_label)
            self.assertEqual(find_candidates(None, title, detail, other)[0], [])
        index.sources = {"9401990009": {"sha256": "0" * 64, "page": 5, "url": "https://eec.eaeunion.org/example.pdf"}}
        self.assertEqual(find_candidates(None, title, detail, index)[0], [])

    def test_purpose_is_not_an_article_and_cannot_change_the_ranked_subject(self):
        name = "гидроцилиндры телескопические"
        use = "для сборки автомобилей-самосвалов"
        full = name + " " + use + " грузоподъемностью 18 – 20 т"
        rows = [("8412212001", full, ["Группа", "Цилиндры", full]),
                ("8412904001", "части " + full, ["Группа", "Части", "части " + full]),
                ("8604000000", "машины для ремонта путей", ["Группа", "машины для ремонта путей"])]
        index = CatalogCandidateIndex(rows, _positive_label)
        for title, answer in [
            ("Защитный колпачок", use), ("Бирка", "при ремонте путей"),
            ("Этикетка на гидроцилиндр", "сборка автомобилей-самосвалов"),
            ("Футляр", "из меди"), ("Изделие", use), ("для ремонта путей", ""),
            ("Для сборки автомобилей-самосвалов", ""), ("Ремешок", "для ремонта путей"),
        ]:
            with self.subTest(title=title, answer=answer):
                self.assertEqual(find_candidates(None, title, answer, index), ([], False, PRODUCT_KIND_QUESTION))
        for detail in (use, full[len(name)+1:]):
            matches, _, _ = find_candidates(None, name, detail, index)
            self.assertEqual([r["code"] for r in matches], ["8412212001"])
        self.assertFalse(find_candidates(None, name, use + " грузоподъемностью 80 т", index)[0])
        for code, label, _ in rows[:2]:
            exact, limited, _ = find_candidates(None, label, "", index)
            self.assertEqual([(x["code"], x["needs_branch"]) for x in exact], [(code, True)])
            self.assertFalse(limited)
            self.assertFalse(find_candidates(None, label.replace("18", "17"), "", index)[0])
        parts_only = CatalogCandidateIndex(rows[1:], _positive_label)
        self.assertFalse(find_candidates(None, name, use, parts_only)[0])

    def test_activities_match_only_as_attributes_of_a_named_product(self):
        rows = []
        for i, label in enumerate(("устройства для мойки автомобилей", "средства для чистки зубов",
                                   "станки для резки металла", "приборы для измерения давления",
                                   "машины для печати на тканях", "детали для сборки грузовиков 8704")):
            rows.append((str(1000000000 + i), label, ["Группа", label]))
        index = CatalogCandidateIndex(rows, _positive_label)
        for activity in ("Мойка автомобилей", "Чистка зубов", "Резка металла", "Измерение давления",
                         "Печать на тканях", "Сборка грузовиков 8704"):
            with self.subTest(activity=activity):
                self.assertEqual(find_candidates(None, activity, "", index), ([], False, PRODUCT_KIND_QUESTION))
        for name in ("Средства для чистки зубов", "Средство для чистки зубов"):
            self.assertEqual([r["code"] for r in find_candidates(None, name, "", index)[0]], ["1000000001"])

    def test_distinct_nouns_and_product_lists_survive_stemming(self):
        rows = [("0409000000", "Мед натуральный", ["Группа", "Мед натуральный"]),
                ("7402000000", "Медь нерафинированная", ["Группа", "Медь нерафинированная"]),
                ("4202929100", "сумки дорожные, рюкзаки и сумки спортивные",
                 ["Группа", "сумки дорожные, рюкзаки и сумки спортивные"])]
        index = CatalogCandidateIndex(rows, _positive_label)
        for title, code in (("Мёд", "0409000000"), ("Медь", "7402000000"), ("Рюкзак", "4202929100")):
            self.assertEqual([r["code"] for r in find_candidates(None, title, "", index)[0]], [code])

    def test_seat_supply_and_flooring_subject_are_established_before_choice(self):
        seating = "сиденья типа используемых в моторных транспортных средствах:"
        industrial = "для промышленной сборки моторных транспортных средств товарных позиций 8701 – 8705, их узлов и агрегатов"
        rows = [("9401200001", industrial, ["Группа 94", seating, industrial]),
                ("9401200009", "прочие", ["Группа 94", seating, "прочие"]),
                ("5904100000", "линолеум", ["Группа 59", "Напольные покрытия", "линолеум"]),
                ("5904900001", "с основой из войлока, полученного иглопробивным способом",
                 ["Группа 59", "Покрытия", "прочие:", "с основой из войлока, полученного иглопробивным способом"]),
                ("5904900009", "прочие", ["Группа 59", "Покрытия", "прочие:", "прочие"])]
        index = CatalogCandidateIndex(rows, _positive_label)
        for title, detail, expected in (
            ("Сиденье для автомобиля", "", None),
            ("Сиденье для автомобиля", "готовое сиденье для замены при ремонте", "9401200009"),
            ("Сиденье для автомобиля", industrial, "9401200001"),
            ("Сиденье для автомобиля", "для промышленной сборки", None),
            ("Сиденье для автомобиля, для замены при ремонте", industrial, None),
            ("Сиденье для автомобиля, для замены при ремонте", "назначение не указано", None),
            ("Сиденье для автомобиля, назначение не указано", "для замены при ремонте", "9401200009"),
            ("Сиденье для автомобиля", "только чехол для замены при ремонте", None),
            ("Сиденье автомобильное", "запасная часть для замены сиденья, не для промышленной сборки", "9401200009"),
            ("Сиденье автомобильное", "часть сиденья, не для промышленной сборки", None),
            ("Напольное покрытие на текстильной основе", "линолеум", "5904100000"),
            ("Напольное покрытие на текстильной основе", "не линолеум, с основой из войлока, полученного иглопробивным способом", "5904900001"),
            ("Прочее напольное покрытие на текстильной основе", "не из иглопробивного войлока", "5904900009"),
            ("Напольное покрытие", "неизвестно", None),
            ("Клей для линолеума", "линолеум", None),
            ("Напольное покрытие", "", None),
            ("Напольное покрытие", "натуральный линолеум в рулоне", "5904100000"),
            ("Линолеум на войлоке", "линолеум", None),
            ("Линолеум", "возможно ПВХ", None),
        ):
            with self.subTest(title=title, detail=detail):
                candidates, _, question = find_candidates(None, title, detail, index)
                self.assertEqual([r["code"] for r in candidates], [expected] if expected else [])
                if expected:
                    self.assertIsNotNone(narrow_candidates(candidates, [])[1])
                else:
                    self.assertIn(question, PRODUCT_QUESTIONS)

        for outside in ("Сиденье для самолёта", "Сиденье для унитаза", "Сиденье офисное",
                        "Напольное покрытие из поливинилхлорида"):
            self.assertIsNone(index.seat_floor_candidates(outside, ""))

    def test_identify_seat_before_using_supply_words_or_falling_back_to_search(self):
        parent = "сиденья типа используемых в моторных транспортных средствах:"
        assembly = "для промышленной сборки моторных транспортных средств товарной позиции 8703"
        label = "для промышленной сборки моторных транспортных средств товарных позиций 8701 – 8705"
        replace = "готовое сиденье для замены при ремонте"
        index = CatalogCandidateIndex([
            ("9401200001", label, ["94", parent, label]),
            ("9401200009", "прочие", ["94", parent, "прочие"]),
        ], _positive_label)
        for title in ("Сиденье автомобиля", "Готовое переднее левое сиденье автомобиля",
                      "Переднее левое сиденье для легкового автомобиля", "Переднее сидение автомобиля", "Автосиденье",
                      "Заднее правое автомобильное сиденье", "Сиденье автомобильное со встроенным подголовником"):
            for answer, code in (("", None), (replace, "9401200009"), (assembly, "9401200001")):
                with self.subTest(title=title, answer=answer):
                    self.assertIsNotNone(index.seat_floor_candidates(title, answer))
                    matches, _, notice = find_candidates(None, title, answer, index)
                    self.assertEqual([r["code"] for r in matches], [code] if code else [])
                    if code:
                        self.assertTrue(matches[0]["needs_branch"])
                    else:
                        self.assertIn(notice, PRODUCT_QUESTIONS)

        for title in ("9401200009", "9401 20 000 1"):
            rows, limited, notice = find_candidates(None, title, "", index)
            self.assertEqual([r["code"] for r in rows], [title.replace(" ", "")])
            self.assertTrue(rows[0]["needs_branch"])
            self.assertNotIn("seat_floor_confirmed", rows[0])
            self.assertFalse(limited)
            self.assertIsNone(notice)
        for number in ("940120000", "9401200007", "19401200009"):
            self.assertFalse(find_candidates(None, number, "", index)[0])
        for title in ("Автомобиль легковой с детским сиденьем", "Водительское автосиденье"):
            self.assertIn("вид и назначение самого изделия", index.seat_floor_candidates(title, "")[1])

        unclear = "Сиденье автомобильное с подголовником"
        for title in (unclear, "Подголовник сиденья автомобиля", "Подголовник автомобильного сиденья",
                      "Сиденье автомобильное с отдельным подголовником",
                      "Комплект из сиденья автомобиля и отдельного подголовника",
                      "Чехол на переднее левое сиденье автомобиля", "Подголовник для переднего сиденья",
                      "Чехлы для автомобильных сидений", "Подголовники сидений автомобилей",
                      "Комплект с передним левым сиденьем автомобиля", "Набор с водительским сиденьем",
                      "Комплект с автосиденьем", "Чехол для автосиденья", "Комплект со съемным сидением автомобиля",
                      "Каркас автомобильного сиденья", "Сиденье и подголовник для автомобиля"):
            for answer in ("", replace, assembly):
                with self.subTest(title=title, answer=answer):
                    review = index.seat_floor_candidates(title, answer)
                    self.assertIsNotNone(review)
                    self.assertFalse(review[0])
                    self.assertIn(review[1], PRODUCT_QUESTIONS)
        rows, question = index.seat_floor_candidates(unclear, "встроенный подголовник, для замены при ремонте")
        self.assertEqual([r["code"] for r in rows], ["9401200009"])
        self.assertIsNone(question)
        for title in ("Сиденье для самолёта", "Сиденье для унитаза", "Автомобиль легковой",
                      "Переднее ветровое стекло", "Комплект проводов для автомобиля", "9401200009"):
            self.assertIsNone(index.seat_floor_candidates(title, ""))

    def test_mixed_table_sets_require_joint_packing_and_documented_counts(self):
        base = ["Группа 82", "Ложки, вилки:"]
        label = "из коррозионностойкой стали"
        parent = "наборы кухонных или столовых приборов прочие:"
        index = CatalogCandidateIndex([("8215201000", label, [*base, parent, label])], _positive_label)
        finish = "из нержавеющей стали, без покрытия"
        confirm = "один набор, 1 столовый нож и 1 ложка, " + finish
        prefix = "Набор столовых приборов: "
        for desc, facts, ok in (
            (prefix + "1 столовый нож и 1 ложка", finish, True),
            (prefix + "1 столовый нож и один половник", finish, True),
            (prefix + "два столовых ножа, один нож для масла и один нож для рыбы", finish, True),
            (prefix + "четыре ножа столовых, две вилки и два ножа для сливочного масла", finish, True),
            (prefix + "пять ножей столовых и пять половников", finish, True),
            (prefix + "три ножа столовых, одна вилка и один нож для рыбы", finish, False),
            (prefix + "2 столовых ножа и 1 нож для масла", finish, False),
            (prefix + "1 нож для масла и 1 нож для рыбы", finish, True),
            (prefix + "1 столовый нож и ,5 половника", finish, False),
            (prefix + "1 столовый нож и 1 нож неизвестного типа", finish, False),
            (prefix + "1 столовый нож, 1 половник и 1 подсвечник", finish, False),
            (prefix + "1 столовый нож и 1 нож для масла", "отдельные товары, " + finish, False),
            ("Столовый нож и нож для рыбы", "один набор, 1 столовый нож и 1 нож для рыбы, " + finish, True),
            ("Столовый нож и нож для рыбы", "один набор, 1 столовый нож и 1 нож для масла, " + finish, False),
            ("1 столовый нож и 1 половник", finish, False),
            (prefix + "1 столовый нож и половник", finish, False),
            (prefix + "2 столовых ножа и 2 ложки", finish, True),
            (prefix + "2 ножа столовых; 2 ложки", finish, True),
            ("Нож столовый и ложка", confirm, True),
            ("Ножи столовые и ложки", "один набор, два ножа столовых и две ложки, " + finish, True),
            (prefix + "1 столовый нож, .5 ложки", finish, False),
            (prefix + ".5 столовых ножей и 5 ложек", finish, False),
            (prefix + "1 столовый нож, ,5 ложки", finish, False),
            (prefix + "1 столовый нож,5 ложек", finish, False),
            ("Столовый нож и ложка", "один набор, 1 столовый нож, .5 ложки, " + finish, False),
            ("Столовый нож и ложка", "один набор, 1 столовый нож, ,5 ложки, " + finish, False),
            (prefix + "2 столовых ножа и 1 ложка", finish, False),
            (prefix + "два столовых ножа, одна ложка и одна вилка", finish, True),
            ("Столовый нож и ложка", confirm, True), ("Столовый нож и ложка", finish, False),
            ("1 столовый нож и 1 ложка", finish, False), ("1 столовый нож и 1 ложка", confirm, True),
            (prefix + "2 столовых ножа и 1 ложка", confirm, False),
            ("Футляр для столового ножа и ложки", confirm, False),
            (prefix + "1 столовый нож и 1 ложка для обуви", finish, False),
            (prefix + "1 столовый нож и 1 ложка", "товары поставляются отдельно, " + finish, False),
        ):
            with self.subTest(description=desc, clarification=facts):
                rows, _, question = find_candidates(None, desc, facts, index)
                self.assertEqual([r["code"] for r in rows], ["8215201000"] if ok else [])
                if ok:
                    self.assertTrue(rows[0]["needs_branch"])
                    self.assertTrue(narrow_candidates(rows, [])[1])
                else:
                    self.assertIn(question, PRODUCT_QUESTIONS)
        self.assertIsNone(index.review_mixed_cutlery("Одна чайная ложка", finish))
        wrong, prompt = index.review_mixed_cutlery(prefix + "1 столовый нож, .5 ложки", finish)
        self.assertEqual(wrong, [])
        self.assertIn(prompt, PRODUCT_QUESTIONS)

    def test_serving_utensils_count_as_complete_articles_in_the_same_set(self):
        leaf = "прочие"
        path = ["Группа 82", "Ложки, вилки:", "наборы кухонных или столовых приборов прочие:", leaf]
        index = CatalogCandidateIndex([("8215209000", leaf, path)], _positive_label)
        title = "Набор столовых приборов: "
        material = "все приборы из алюминия, без покрытия"
        for items, answer, fits in (
            ("1 столовый нож и 1 шумовка", material, True),
            ("2 столовых ножа и две лопаточки для тортов", material, True),
            ("1 ложка и пять лопаток для торта", material, True),
            ("1 ложка и 1 пара щипцов для сахара", material, True),
            ("1 ложка и одни щипцы для сахара", material, True),
            ("2 столовых ножа и 1 пара щипцов для сахара", material, False),
            ("2 столовых ножа и щипцы для сахара", material, False),
            ("2 столовых ножа и щипцы для сахара", "2 столовых ножа и 2 пары щипцов для сахара, " + material, True),
            ("1 столовый нож и 1 пара щипцов для сахара", "1 столовый нож и 2 пары щипцов для сахара, " + material, False),
            ("2 столовых ножа и пара щипцов для сахара", material, False),
            ("1 столовый нож и .5 шумовки", material, False),
            ("1 ложка и две лопатки для цемента", material, False),
            ("1 столовый нож и пара щипцов для льда", material, False),
            ("1 ложка и одни вилки", material, False),
        ):
            with self.subTest(items=items, answer=answer):
                hits, _, question = find_candidates(None, title + items, answer, index)
                self.assertEqual([row["code"] for row in hits], ["8215209000"] if fits else [])
                if fits:
                    self.assertIsNotNone(narrow_candidates(hits, [])[1])
                else:
                    self.assertIn(question, PRODUCT_QUESTIONS)

    def test_individual_serving_articles_enforce_material_and_plating_in_inflected_forms(self):
        branch = ["Группа 82", "Ложки, вилки:", "прочие:", "прочие:"]
        index = CatalogCandidateIndex([("8215999000", "прочие", [*branch, "прочие"])], _positive_label)
        for name in ("Шумовки", "Лопаточки для тортов", "1 шумовка", "1 пара щипцов для сахара",
                     "Две лопатки для торта", "Три ложки"):
            for detail, expected in (("", []), ("без покрытия", []), ("из алюминия, без покрытия", ["8215999000"]),
                                     ("отдельные приборы из алюминия, без покрытия", ["8215999000"])):
                with self.subTest(name=name, detail=detail):
                    hits, _, q = find_candidates(None, name, detail, index)
                    plural = name in {"Шумовки", "Лопаточки для тортов", "Две лопатки для торта", "Три ложки"}
                    accepted = expected if not plural or detail.startswith("отдельные приборы ") else []
                    self.assertEqual([row["code"] for row in hits], accepted)
                    if plural and not detail.startswith("отдельные приборы "):
                        self.assertIn("поставляются", q)
                    if accepted:
                        self.assertIsNotNone(narrow_candidates(hits, [])[1])
                    else:
                        self.assertIn(q, PRODUCT_QUESTIONS)
        for title, facts, ok in (
            ("Две пары щипцов для сахара", "из алюминия, без покрытия", False),
            ("Две пары щипцов для сахара", "отдельные приборы из алюминия, без покрытия", True),
            ("1 пара щипцов для сахара", "из алюминия, без покрытия", True),
            ("Щипцы для сахара, 2 шт.", "из алюминия, без покрытия", False),
            ("Щипцы для сахара, 2 шт.", "отдельные приборы из алюминия, без покрытия", True),
            ("2 пары щипцов для сахара", "отдельные приборы, 3 шт., из алюминия, без покрытия", False),
            ("Пара щипцов", "для сахара, из алюминия, без покрытия", True),
            ("Щипцы для льда", "для сахара, из алюминия, без покрытия", False),
            ("Шумовки", "набор, из алюминия, без покрытия", False),
        ):
            result = index.single_cutlery_candidates(title, facts)
            self.assertEqual([r["code"] for r in result[0]] if result else [], ["8215999000"] if ok else [])
        self.assertEqual(index.single_cutlery_candidates(
            "Шумовки из алюминия", "из меди, без покрытия")[0], [])
        for title, subject in (("1 ложка и 1 щипцы", "какие приборы"),
                               ("1 столовый нож и 1 лопатка", "число столовых ножей"),
                               ("1 ложка и 1 щипцы для льда", "какие приборы")):
            hits, q = index.cutlery_set_candidates("Набор столовых приборов: " + title, "из алюминия, без покрытия")
            self.assertFalse(hits)
            self.assertIn(subject, q)

    def test_confirmed_set_keeps_its_composition_in_material_questions(self):
        index = CatalogCandidateIndex([], _positive_label)
        title = "Набор столовых приборов: 1 столовый нож и 1 половник"
        different = "столовый нож из нержавеющей стали, половник из алюминия, без покрытия"
        for desc, detail, wording in (
            (title, "из металла, без покрытия", "материал всех приборов по документам"),
            (title, "из алюминия", "сохраните в том же поле"),
            (title, different, "отдельная проверка"),
            (title + ", из алюминия", "покрытие неизвестно", "какие изделия"),
            (title + ", без покрытия", "из алюминия, покрытие неизвестно", "какие изделия"),
            (title + ", без покрытия, из металла", "из алюминия, все изделия", "какие изделия"),
            (title + ", из алюминия, материал неизвестен", "из алюминия, без покрытия", "подтвердите"),
            (title.replace("1 половник", "половник"), different, "подтвердите поставку"),
            (title, different.replace("половник", "ложка"), "подтвердите поставку"),
            (title + ", из металла", "без покрытия", "материал всех приборов по документам"),
            (title.replace("1 столовый нож", "2 столовых ножа"), different, "меньше"),
        ):
            with self.subTest(desc=desc, detail=detail):
                rows, question = index.review_mixed_cutlery(desc, detail)
                self.assertEqual(rows, [])
                self.assertIn(question, PRODUCT_QUESTIONS)
                self.assertIn(wording, question.lower())

    def test_counted_unnamed_article_must_be_identified_in_a_set(self):
        index = CatalogCandidateIndex([], _positive_label)
        name = "Набор столовых приборов"
        for title, detail, expected in (
            (name + ": 1 столовый нож и 1 прибор", "из металла, без покрытия", "число столовых ножей"),
            (name + ": один прибор и один столовый нож", "из алюминия, без покрытия", "число столовых ножей"),
            (name, "один набор, 1 столовый нож и 1 прибор", "число столовых ножей"),
            (name + ": 1 ложка и 1 предмет", "из алюминия, без покрытия", "какие приборы"),
        ):
            with self.subTest(title=title, detail=detail):
                rows, question = index.cutlery_set_candidates(title, detail)
                self.assertEqual(rows, [])
                self.assertIn(question, PRODUCT_QUESTIONS)
                self.assertIn(expected, question)
        self.assertIsNone(index.review_mixed_cutlery(name, "из алюминия, без покрытия"))
        self.assertIsNone(index.review_mixed_cutlery("Отдельная вилка", "без покрытия"))

    def test_single_cutlery_keeps_the_article_and_requires_its_own_coating(self):
        base = ["Группа 82", "Ложки, вилки, половники:", "прочие:"]
        metal = "из коррозионностойкой стали"
        paths = {"8215910000": base + ["покрытые драгоценным металлом гальваническим способом"],
                 "8215991000": base + ["прочие:", metal], "8215999000": base + ["прочие:", "прочие"]}
        index = CatalogCandidateIndex([(code, path[-1], path) for code, path in paths.items()], _positive_label)
        for item in ("Отдельная ложка", "Отдельная вилка", "Половник", "Нож для сливочного масла",
                     "Одна чайная ложка", "Лопатка для торта", "Щипцы для сахара"):
            for facts, code in (("", None), ("ни одно", None), ("все изделия", None),
                                ("без покрытия", "8215991000"),
                                ("покрыта драгоценным металлом гальваническим способом", "8215910000")):
                original = item + " из нержавеющей стали"
                with self.subTest(item=item, facts=facts):
                    result, _, question = find_candidates(None, original, facts, index)
                    self.assertEqual([r["code"] for r in result], [code] if code else [])
                    if code:
                        self.assertTrue(result[0]["needs_branch"])
                        self.assertTrue(narrow_candidates(result, [])[1])
                    else:
                        self.assertIn(question, PRODUCT_QUESTIONS)
        for name, response, code in (
            ("Ложка из алюминия", "без покрытия", "8215999000"),
            ("Вилка", "без покрытия", None),
            ("Ложка из нержавеющей стали без покрытия", "покрыта драгоценным металлом гальваническим способом", None),
            ("Вилка из нержавеющей стали", "из латуни без покрытия", None),
            ("Ложка из нержавеющей стали", "часть ложек покрыта", None),
            ("Вилка электрическая из нержавеющей стали", "без покрытия", None),
            ("Ложка из пластмассы", "без покрытия", None),
        ):
            result, _, _ = find_candidates(None, name, response, index)
            self.assertEqual([r["code"] for r in result], [code] if code else [])
        for name in ("Футляр для ложки", "Набор столовых приборов"):
            self.assertIsNone(index.single_cutlery_candidates(name, "без покрытия"))
        fixed = "Столовый нож с фиксированным лезвием"
        blades = ["Группа 82", "Ножи с режущими лезвиями:", "прочие:", "столовые ножи с фиксированными лезвиями:"]
        index = CatalogCandidateIndex([("8211910001", label, blades + [label]) for label in
                                      ["столовые ножи с ручкой и лезвием из коррозионностойкой стали"]] +
                                      [("8211910009", "прочие", blades + ["прочие"])], _positive_label)
        for detail, code in (("", None), ("лезвие из коррозионностойкой стали", None),
                             ("ручка и лезвие из дерева", None), ("ручка из дерева, лезвие из пластика", None),
                             ("ручка и лезвие из коррозионностойкой стали", "8211910001"),
                             ("ручка из дерева, лезвие из коррозионностойкой стали", "8211910009")):
            rows, _, question = find_candidates(None, fixed, detail, index)
            self.assertEqual([row["code"] for row in rows], [code] if code else [])
            if not code:
                self.assertIn(question, PRODUCT_QUESTIONS)
        for article in ("Футляр для ложки", "Ручка столового ножа"):
            self.assertFalse(find_candidates(None, article, "все изделия", index)[0])
        evidence = "ручка и лезвие из коррозионностойкой стали"
        for desc, detail, positive in (
            ("Нож столовый с фиксированным лезвием", evidence, True),
            ("Столовый нож", evidence, False),
            ("Столовый нож", "с фиксированным лезвием, " + evidence, True),
            ("Нож столовый складной", "с фиксированным лезвием, " + evidence, False),
        ):
            matches, _, notice = find_candidates(None, desc, detail, index)
            self.assertEqual(bool(matches), positive)
            if positive:
                self.assertTrue(matches[0]["needs_branch"])
                self.assertTrue(narrow_candidates(matches, [])[1])
            else:
                self.assertIn(notice, PRODUCT_QUESTIONS)
        from app.services.local_catalog_candidates import exclude_unconfirmed_fixed_knives
        for desc in ("Складной столовый нож", "Ручка для столового ножа", "Лезвие для столового ножа"):
            self.assertEqual(exclude_unconfirmed_fixed_knives(index.rows, desc), [])
        self.assertEqual(len(exclude_unconfirmed_fixed_knives(index.rows, "8211 91 000 1")), 1)

    def test_cutlery_sets_require_the_plating_scope_of_the_actual_articles(self):
        other = "наборы кухонных или столовых приборов прочие:"
        plated = ("наборы кухонных или столовых приборов, содержащие, по крайней мере, "
                  "одно изделие, покрытое драгоценным металлом гальваническим способом:")
        steel = "из коррозионностойкой стали"
        all_plated = "содержащие только изделия, покрытые драгоценным металлом гальваническим способом"
        rows = [
            ("8215201000", [other, steel]), ("8215209000", [other, "прочие"]),
            ("8215102000", [plated, all_plated]), ("8215103000", [plated, "прочие:", steel]),
            ("8215108000", [plated, "прочие:", "прочие"]),
        ]
        index = CatalogCandidateIndex([(code, path[-1], ["Группа 82", "Ложки, вилки:", *path])
                                       for code, path in rows], _positive_label)
        name = "Набор столовых приборов из нержавеющей стали"
        for description, answer, expected in (
            (name, "", None), (name, "без покрытия", "8215201000"),
            (name, "только часть", "8215103000"), (name, "все", "8215102000"),
            (name + ", часть изделий покрыта драгоценным металлом гальваническим способом", "", "8215103000"),
            (name + ", все изделия покрыты драгоценным металлом гальваническим способом", "", "8215102000"),
            ("Наборы кухонных или столовых приборов прочие из коррозионностойкой стали", "", None),
            ("Наборы кухонных или столовых приборов прочие из коррозионностойкой стали", "ни одно", "8215201000"),
            (name + " без покрытия", "все", None), (name, "все?", None),
            (name, "покрытие только на футляре", None), (name, "часть покрыта лаком", None),
            ("Набор столовых приборов", "только часть", None),
            ("Набор столовых приборов", "из коррозионностойкой стали, только часть", "8215103000"),
            ("Набор столовых приборов из алюминия", "без покрытия", "8215209000"),
            ("Набор столовых приборов из алюминия", "только часть", "8215108000"),
            ("Набор столовых приборов: 1 столовый нож и 1 половник", "все изделия из алюминия, без покрытия", "8215209000"),
            ("Набор столовых приборов: 1 столовый нож и 1 половник", "все приборы из алюминия, только часть", "8215108000"),
            ("Набор столовых приборов: 1 нож для рыбы и 1 нож для масла", "из алюминия, все изделия", "8215102000"),
            ("Набор столовых приборов: одна ложка и одна вилка", "из алюминия, без покрытия", "8215209000"),
            ("Нож для масла и половник", "один набор, 1 нож для масла и 1 половник, из алюминия, без покрытия", "8215209000"),
            ("Нож для масла и половник", "из алюминия, без покрытия", None),
            ("Набор столовых приборов: ложка и вилка", "из алюминия, без покрытия", None),
            ("Набор столовых приборов из алюминия", "из коррозионностойкой стали, без покрытия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка, из алюминия", "из нержавеющей стали, без покрытия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка", "упаковка из алюминия, без покрытия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка", "из металла, без покрытия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка из алюминия", "без покрытия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка, все приборы из алюминия", "без покрытия", "8215209000"),
            ("Набор столовых приборов: 1 ложка и 1 вилка без покрытия", "все приборы из алюминия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка без покрытия", "из нержавеющей стали, без покрытия", "8215201000"),
            ("Набор столовых приборов: 1 ложка и 1 вилка без покрытия", "из алюминия, все изделия", None),
            ("Набор столовых приборов: 1 ложка и 1 вилка из алюминия", "все приборы из алюминия, без покрытия", "8215209000"),
            ("Набор столовых приборов: 1 ложка и 1 вилка из алюминия", "из нержавеющей стали, без покрытия", None),
            ("Набор столовых приборов из алюминия", "один набор, 1 ложка и 1 вилка без покрытия", None),
            ("Набор столовых приборов", "все изделия покрыты драгоценным металлом гальваническим способом", None),
            ("Набор столовых приборов, все изделия покрыты драгоценным металлом гальваническим способом",
             "все изделия из алюминия", "8215102000"),
            (name, "ни одного", "8215201000"), (name, "ни одно изделие", "8215201000"),
            (name, "все изделия", "8215102000"),
        ):
            with self.subTest(description=description, answer=answer):
                matches, _, prompt = find_candidates(None, description, answer, index)
                self.assertEqual([m["code"] for m in matches], [expected] if expected else [])
                if matches:
                    self.assertTrue(matches[0]["needs_branch"])
                    self.assertIsNotNone(narrow_candidates(matches, [])[1])
                else:
                    self.assertIn(prompt, PRODUCT_QUESTIONS)
        from app.services.local_catalog_candidates import exclude_unrelated_cutlery_sets
        single = {"code": "8215991000", "label": steel, "path": ["Группа 82", "Ложки, вилки:", "прочие:", steel]}
        for description in ("Отдельная вилка из нержавеющей стали", "Столовая ложка", "Половник",
                            "Футляр для набора столовых приборов"):
            self.assertEqual(exclude_unrelated_cutlery_sets([*index.rows, single], description), [single])
        self.assertEqual([r["code"] for r in exclude_unrelated_cutlery_sets(index.rows, "8215 10 300 0")], ["8215103000"])

    def test_tyre_state_and_vehicle_must_belong_to_the_same_finished_article(self):
        heading = "Шины и покрышки пневматические резиновые, восстановленные или бывшие в употреблении:"
        path = ["Группа 40", heading, "шины и покрышки восстановленные:"]
        passenger = "для легковых автомобилей (включая грузопассажирские автомобили-фургоны и спортивные автомобили)"
        commercial = "для автобусов или моторных транспортных средств для перевозки грузов"
        used = ["Группа 40", heading, "шины и покрышки пневматические, бывшие в употреблении:", "прочие"]
        index = CatalogCandidateIndex([("4012110000", passenger, path + [passenger]),
                                       ("4012120000", commercial, path + [commercial]),
                                       ("4012200009", "прочие", used)], _positive_label)
        for desc, fact, target in (
            ("Автомобильная шина", "восстановленная, для спортивного автомобиля", "4012110000"),
            ("Для автобуса: восстановленные шины", "", "4012120000"),
            ("Покрышка для грузовика", "была в употреблении, затем восстановлена", "4012120000"),
            ("Шина бывшая в эксплуатации для грузовика", "без восстановления", "4012200009"),
        ):
            with self.subTest(desc=desc, fact=fact):
                candidates, _, _ = find_candidates(None, desc, fact, index)
                rows, question = narrow_candidates(candidates, [])
                self.assertEqual([r["code"] for r in rows], [target])
                self.assertTrue(rows[0]["needs_branch"])
                agreed, pending = narrow_candidates(rows, [question["options"][0]["value"]])
                self.assertIsNone(pending)
                self.assertFalse(agreed[0]["needs_branch"])
        for desc, fact in (
            ("Восстановленная покрышка", ""), ("Новая шина для грузовика", "восстановлена"),
            ("Шины б/у для автобуса", ""), ("Автомобильная шина", "назначение неизвестно"),
            ("Покрышка восстановленная для автобуса", "для легкового автомобиля"),
            ("Шина для автобуса", "восстановленная?"),
            ("Шина", "восстановленная, для автобуса？"),
            ("Шина восстановленная для автобуса?", ""),
            ("Шина", "восстановленная для прицепа легкового автомобиля"),
            ("Шина", "восстановленная для полуприцепа грузового автомобиля"),
            ("Шина", "восстановленная для сельскохозяйственного прицепа; для перевозки грузов"),
            ("Шина", "для автобуса, восстановленная ли — уточняется"),
            ("Шина", "восстановленная для автобуса, в продажу поступает только протектор"),
            ("Шина", "восстановленная, цельная (без давления), для автобуса"),
            ("Шина", "ортопедическая для фиксации, восстановленная, для водителя легкового автомобиля"),
            ("Шина", "восстановленная для легкового прицепа"),
            ("Шина автомобильная", "восстановленная для самолёта, доставляется на грузовом автомобиле"),
            ("Шина автомобильная", "восстановленная легковая, на диске в сборе"),
            ("Шина автомобильная", "восстановленная, в комплекте с диском для грузовика"),
            ("Шина для автобуса, восстановление не подтверждено", ""),
        ):
            with self.subTest(desc=desc, fact=fact):
                rows, _, question = find_candidates(None, desc, fact, index)
                self.assertEqual(rows, [])
                self.assertTrue(question)
        for accessory in ("Камера для шины грузовика", "Чехол для легковой шины"):
            self.assertIsNone(index.tyre_candidates(accessory, "восстановленная"))

    def test_tyre_size_qualifies_only_the_branch_using_the_rim_diameter(self):
        passenger = "для легковых автомобилей"
        bus = "для автобусов или моторных транспортных средств для перевозки грузов"
        new = ["Группа 40", "Шины и покрышки пневматические резиновые новые:"]
        retreaded = ["Группа 40", "Шины и покрышки пневматические резиновые:",
                     "шины и покрышки восстановленные:"]
        small = "с посадочным диаметром не более 16 дюймов"
        index = CatalogCandidateIndex([
            ("4011100003", small, new + [passenger, small]),
            ("4011100009", "прочие", new + [passenger, "прочие"]),
            ("4011201000", "с индексом нагрузки не более 121", new + [bus, "с индексом нагрузки не более 121"]),
            ("4011209000", "с индексом нагрузки более 121", new + [bus, "с индексом нагрузки более 121"]),
            ("4012110000", passenger, retreaded + [passenger]),
            ("4012120000", bus, retreaded + [bus]),
        ], _positive_label)
        for description, facts, codes in (
            ("Шина 205/75 R17.5", "восстановленная для автобуса", ["4012120000"]),
            ("205/75 Р17,5 покрышка для легкового автомобиля", "восстановленная", ["4012110000"]),
            ("Новая шина для легкового автомобиля", "типоразмер 195/60R16", ["4011100003"]),
            ("Новая шина для легкового автомобиля 195/60 R16.5", "", ["4011100009"]),
            ("Шина 205/75 R17.5", "новая для автобуса", ["4011201000", "4011209000"]),
            ("Шина 205/75 R17.5", "для автобуса", []),
            ("Шина 205/75 R17.5", "восстановленная", []),
            ("Восстановленная шина 205/75 R17.5 для автобуса", "225/75 R17.5", []),
            ("Шина 205/75 R17.5", "для автобуса, восстановленная?", []),
            ("Шина 205/75 R17.5", "восстановленная для автобуса и легкового автомобиля", []),
            ("Шина 205/75 R17.5-18", "восстановленная для автобуса", []),
        ):
            with self.subTest(description=description, facts=facts):
                rows, _, notice = find_candidates(None, description, facts, index)
                self.assertCountEqual([r["code"] for r in rows], codes)
                if not rows:
                    self.assertTrue(notice)
                    continue
                self.assertTrue(all(r["needs_branch"] for r in rows))
                self.assertEqual(rows[0]["evidence"], [v for v in (description, facts) if v])
                if len(rows) == 1:
                    _, question = narrow_candidates(rows, [])
                    chosen, left = narrow_candidates(rows, [question["options"][0]["value"]])
                    self.assertIsNone(left)
                    self.assertFalse(chosen[0]["needs_branch"])

    def test_documented_load_index_uses_both_source_bounds_and_an_explicit_choice(self):
        base = ["Группа 40", "Шины и покрышки пневматические резиновые новые:",
                "для автобусов или моторных транспортных средств для перевозки грузов:"]
        def test_index(low, high):
            left = f"с индексом нагрузки не более {low}"
            right = f"с индексом нагрузки более {high}"
            return CatalogCandidateIndex([("4011201000", left, base+[left]),
                                          ("4011209000", right, base+[right])], _positive_label)

        idx = test_index(121, 121)
        article = "Шина новая для автобуса 205/75 R17.5"
        low, high = "4011201000", "4011209000"
        for description, detail, expected in (
            (article+", индекс нагрузки 121", "", [low]),
            (article, "ИНДЕКС НАГРУЗКИ: 122", [high]),
            (article, "индекс нагрузки 120; индекс скорости M", [low]),
            (article, "", [low, high]),
            (article, "индекс скорости M", [low, high]),
            (article, "индекс нагрузки 122?", []),
            (article, "индекс нагрузки 121/119", []),
            (article, "индекс нагрузки 121–122", []),
            (article, "индекс нагрузки 121,5", []),
            (article, "индекс нагрузки около 121", []),
            (article, "индекс нагрузки 999", []),
            (article, "индекс нагрузки 122 кг", []),
            (article+", индекс нагрузки 121", "индекс нагрузки 122", []),
            (article+", индекс нагрузки не указан", "индекс нагрузки 122", [high]),
            ("Новые шины для городских автобусов", "индекс нагрузки 121", [low]),
            ("Новая шина для грузовика", "индекс нагрузки 122", [high]),
        ):
            with self.subTest(description=description, detail=detail):
                rows, _, notice = find_candidates(None, description, detail, idx)
                self.assertEqual([row["code"] for row in rows], expected)
                self.assertTrue(all(row["needs_branch"] for row in rows))
                if len(rows) != 1:
                    self.assertIn(notice, PRODUCT_QUESTIONS)
                    continue
                self.assertEqual(rows[0]["evidence"], [v for v in (description, detail) if v])
                _, question = narrow_candidates(rows, [])
                chosen, pending = narrow_candidates(rows, [question["options"][0]["value"]])
                self.assertIsNone(pending)
                self.assertFalse(chosen[0]["needs_branch"])

        for description, detail in ((article + ", индекс скорости 122", ""),
                                    (article, "индекс скорости: 121")):
            rows, _, notice = find_candidates(None, description, detail, idx)
            self.assertEqual(rows, [])
            self.assertIn("индекс нагрузки", notice)

        # Read the comparison from the selected edition. A mismatched pair
        # in another snapshot cannot prove that one side is the complement.
        for bound, expected in [((125,125), [low]), ((120,125), [low,high])]:
            rows, _, _ = find_candidates(None, article, "индекс нагрузки 122", test_index(*bound))
            self.assertEqual([r["code"] for r in rows], expected)

    def test_tyre_marking_on_an_accessory_does_not_replace_the_original_article(self):
        from app.services.local_catalog_candidates import exclude_unrelated_tyres
        finished = {"code": "4012120000", "path": ["40", "Шины и покрышки...",
                    "шины и покрышки восстановленные:", "для автобусов"]}
        tread = {"code": "4012903000", "path": ["40", "Шины и покрышки...", "прочие:", "шинные протекторы"]}
        tube = {"code": "4013100009", "path": ["40", "Камеры резиновые:", "для автобусов"]}
        for subject, detail in (
            ("Диск 205/75 R17.5", "восстановленная для автобуса"),
            ("Вентиль", "новая для автобуса, 205/75 R17.5"),
            ("Тормозной барабан 205/75 R17.5", "восстановленная для автобуса"),
            ("Камера резиновая для шины", "новая для автобуса"),
            ("Шинный протектор для шины", ""),
            ("Чехол для шины", "восстановленная для легкового автомобиля"),
        ):
            with self.subTest(subject=subject, detail=detail):
                self.assertEqual(exclude_unrelated_tyres([tread, finished, tube], subject, detail), [tread, tube])

    def test_rubber_thread_core_section_and_otherwise_identical_leaves(self):
        name = "Вулканизованные резиновые нити и корд"
        coat = "резиновые нить и шнур, с текстильным покрытием"
        group = ["Группа 40", "Пластины, листы, полосы или ленты, прутки и профили:"]
        index = CatalogCandidateIndex([
            ("4007000000", name, ["Группа 40", name]),
            ("4008190000", "прочие", group + ["из пористой резины:", "прочие"]),
            ("4008290000", "прочие", group + ["из непористой резины:", "прочие"]),
            ("4008219000", "прочие", group + ["из непористой резины:", "пластины:", "прочие"]),
            ("5604100000", coat, ["Группа 56", "Нити с покрытием", coat]),
        ], _positive_label)
        solid = "целиком из вулканизованной резины, "
        for product, detail, expected in [
            ("Резиновая нить", solid + "диаметр 0,5 см", "4007000000"),
            ("Резиновая нить", solid + "диаметр 5,01 мм, пруток круглого сечения из непористой мягкой резины", "4008290000"),
            ("Резиновая нить", solid + "диаметр 6 мм, пруток круглого сечения из пористой мягкой резины", "4008190000"),
            ("Резиновый корд", "резиновый сердечник, текстильная оплетка", "5604100000"),
        ]:
            with self.subTest(product=product, detail=detail):
                rows, _, _ = find_candidates(None, product, detail, index)
                self.assertEqual([r["code"] for r in rows], [expected])
                choices, question = narrow_candidates(rows, [])
                self.assertTrue(choices[0]["needs_branch"])
                self.assertIsNotNone(question)
                chosen, remaining = narrow_candidates(rows, [question["options"][0]["value"]])
                self.assertFalse(chosen[0]["needs_branch"])
                self.assertIsNone(remaining)
        for product, detail in [
            ("Резиновая нить", ""), ("Резиновый корд", ""),
            ("Резиновый корд", solid + "диаметр 6 мм, пруток круглого сечения из непористой мягкой резины"),
            ("Резиновая нить", solid + "диаметр 5.01 мм"), ("Резиновая нить", solid + "длина 4 мм"),
            ("Резиновая нить", solid + "диаметр 3 мм, оплетка из хлопка"),
            ("Резиновая нить, диаметр 3 мм", solid + "диаметр 6 мм"),
            ("Резиновая нить", solid + "диаметр от 2 до 3 мм"),
            ("Резиновая нить", solid + "диаметр 0 мм"),
            ("Резиновый корд", "текстильный сердечник, покрытие из резины"),
            ("Резиновая нить", "невулканизованная резина"),
        ]:
            with self.subTest(product=product, detail=detail):
                rows, _, notice = find_candidates(None, product, detail, index)
                self.assertEqual(rows, [])
                self.assertIn("сердечник", notice)
                self.assertIn(notice, PRODUCT_QUESTIONS)

    def test_confirmed_category_keeps_conditions_and_rejects_an_accessory(self):
        category = "Светильники настольные"
        rows = [
            ("1100000101", "фонари", ["Группа", "Светильники", "Переносные приборы", "фонари"]),
            ("1100000102", "до предела", ["Группа", "Светильники", category, "до предела"]),
            ("1100000103", "прочие", ["Группа", "Светильники", category, "прочие"]),
        ]
        index = CatalogCandidateIndex(rows, _positive_label)
        found, _, _ = find_candidates(None, "фонарь", category, index)
        self.assertEqual([r["code"] for r in found], [x[0] for x in rows[1:]])
        self.assertTrue(all(r["needs_branch"] for r in found))
        self.assertEqual(len(narrow_candidates(found, [])[1]["options"]), 2)
        for accessory in ("деталь фонаря", "ручка для фонаря"):
            self.assertEqual(index.confirmed_branch(accessory, category), [])

    def test_purpose_conflict_and_related_article_cannot_replace_original_subject(self):
        category, name = "Мебель деревянная типа спальной", "замки, предназначенные для установки в мебели"
        index = CatalogCandidateIndex([
            ("1100000101", "шкафы", ["Группа", "Мебель", "Офисная мебель", "шкафы"]),
            ("1100000102", "прочая", ["Группа", "Мебель", category, "прочая"]),
            ("2200000101", name, ["Группа", "Замки и ключи", name]),
        ], _positive_label)
        self.assertEqual(index.confirmed_branch("шкаф для кухни", category), [])
        self.assertEqual(index.confirmed_branch("шкаф для ванной", category), [])
        for article, expected in (("замок", ["2200000101"]), ("ключ", []), ("замок автомобильный", [])):
            matches = find_candidates(None, article, "используемый в мебели", index)[0]
            self.assertEqual([r["code"] for r in matches], expected)
        for detail in (name, "замки, используемые в мебели"):
            for wrong in ("ключ от мебельного замка", "замок автомобильный", "ручка для шкафа"):
                self.assertEqual(index.confirmed_branch(wrong, detail), [])
            self.assertEqual([r["code"] for r in index.confirmed_branch("мебельный замок", detail)], ["2200000101"])

    def test_direct_material_shared_with_a_deeper_parent_keeps_each_alternative(self):
        title, feature = "Рамки настенные", "из алюминия"
        rows = [("1100000101", feature, ["Группа", title, "с узором", "с ручной отделкой", feature]),
                ("1100000102", feature, ["Группа", title, "прочие", feature]),
                ("1100000103", "из дерева", ["Группа", title, "прочие", "из дерева"])]
        index = CatalogCandidateIndex(rows, _positive_label)
        found, _, _ = find_candidates(None, title, feature, index)
        self.assertEqual([row["code"] for row in found], [r[0] for r in rows[:2]])
        self.assertTrue(all(r["needs_branch"] for r in found))

    def test_exact_article_shared_by_a_material_heading_waits_for_a_branch(self):
        title = "Петли дверные"
        index = CatalogCandidateIndex([
            ("1100000101", title, ["Группа А", "Фурнитура из пластмассы", title]),
            ("2200000102", "прочие", ["Группа Б", "Петли дверные, кронштейны и ручки из меди", "прочие"]),
        ], _positive_label)
        rows, _, _ = find_candidates(None, title, "", index)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["needs_branch"] for r in rows))

    def test_source_pair_requires_an_explicit_use_including_unknown(self):
        goods = "Подставки настольные"
        use = "для детских учреждений 3)"
        index = CatalogCandidateIndex([("1100000001", use, ["Группа", goods, use]),
                                       ("1100000009", "прочие", ["Группа", goods, "прочие"])], _positive_label)
        index.index_intended_use([[("1100000001", use), ("1100000009", "прочие")]])
        for description, allowed in [(goods, ["1100000001", "1100000009"]),
                                     (goods + " для детских учреждений", ["1100000001"])]:
            candidates = index.require_intended_use([index.rows[0]], description, "")
            self.assertEqual([r["code"] for r in candidates], allowed)
            self.assertTrue(all(r["needs_branch"] for r in candidates))
            _, q = narrow_candidates(candidates, [])
            self.assertEqual(q["kind"], "intended_use")
            unknown = q["options"][-1]["value"]
            unresolved, pending = narrow_candidates(candidates, [unknown])
            self.assertEqual(unresolved, [])
            self.assertEqual(pending["intended_use"], {"decision": "unknown", "source_label": use})
            for opt, code in zip(q["options"][:-1], allowed, strict=True):
                selected, question = narrow_candidates(candidates, [opt["value"]])
                self.assertEqual([r["code"] for r in selected], [code])
                self.assertFalse(selected[0]["needs_branch"])
                self.assertIsNone(question)
        self.assertTrue(index.needs_product_name("Изделие для детских учреждений"))

    def test_extra_use_keeps_original_item_and_does_not_turn_an_accessory_into_it(self):
        name = "Столы складные"
        use = "для детских учреждений"
        pair = [("1100000001", use), ("1100000009", "прочие")]
        rows = [(code, label, ["Изделия", name, label]) for code, label in pair]
        rows.append(("2200000009", "прочие", ["Мебель", "Стулья складные для аудиторий", "прочие"]))
        index = CatalogCandidateIndex(rows, _positive_label)
        index.index_intended_use([pair])
        for clarification in ("", name):
            found, _, _ = find_candidates(None, name + " для дома", clarification, index)
            self.assertEqual({r["code"] for r in found}, {c for c, _ in pair})
            self.assertEqual(narrow_candidates(found, [])[1]["kind"], "intended_use")
        self.assertEqual(find_candidates(None, "Чехлы для столов", name, index)[0], [])
        self.assertEqual(find_candidates(None, name + " для дома", use, index)[0], [])

    def test_compound_use_leaf_requires_confirmation_of_its_other_condition(self):
        name = "с креплениями, предназначенные для детских учреждений"
        index = CatalogCandidateIndex([("1100000001", name, ["Мебель", "Стойки", name])], _positive_label)
        found = index.require_intended_use(index.rows, "Стойка", "для детских учреждений")
        self.assertTrue(found[0]["needs_branch"])
        _, question = narrow_candidates(found, [])
        self.assertIn("с креплениями", question["options"][0]["label"])
        self.assertNotEqual(question.get("kind"), "intended_use")
        resolved, question = narrow_candidates(found, [question["options"][0]["value"]])
        self.assertFalse(resolved[0]["needs_branch"])
        self.assertIsNone(question)

    def test_source_pair_requires_two_complementary_terminal_siblings(self):
        index = CatalogCandidateIndex([], _positive_label)
        index.index_intended_use([[("1100000001", "для детских учреждений"), ("1100000002", "прочие"),
                                   ("1100000003", "столы")],
                                  [("2200000001", "с полкой, предназначенные для офисов"), ("2200000009", "прочие")],
                                  [("3300000001", "для взрослых"), ("3300000002", "для детей")]])
        self.assertFalse(index.intended_use)

    def test_single_fruit_keeps_processing_separate_from_variety_and_mixtures(self):
        def row(code, *levels):
            return code, levels[-1], ["Фрукты", *levels]
        fruit = "Инжир и ананасы, свежие или сушеные:"
        records = [row("0804201000", fruit, "инжир:", "свежий"),
                   row("0804209000", fruit, "инжир:", "сушеный"),
                   row("0813509000", "Фрукты сушеные", "смеси орехов или сушеных плодов:", "не содержащие инжира"),
                   row("0810100000", "Прочие фрукты, свежие:", "смородина белая, красная")]
        ix = CatalogCandidateIndex(records, _positive_label)
        for detail, expected in (("свежий","0804201000"),("сушёный","0804209000")):
            rows, _, _ = find_candidates(None, "Инжир", detail, ix)
            self.assertEqual([r["code"] for r in rows], [expected])
            self.assertTrue(rows[0]["needs_branch"])
        for desc, detail in (("Инжир",""), ("Сок из инжира","свежий"), ("Сушеный инжир","свежий"),
                             ("Смесь инжира и ананасов","сушеный")):
            rows, _, q = find_candidates(None, desc, detail, ix)
            self.assertEqual(rows, [])
            self.assertTrue(q)
        self.assertIsNone(ix.fruit_candidates("Белая кровать", ""))

    def test_preserved_fruit_uses_primary_pack_threshold_and_separate_additives(self):
        fresh = "Цитрусовые плоды, свежие или сушеные:"
        cooked = "Фрукты, приготовленные или консервированные иным способом:"
        family = "цитрусовые:"
        source = [("0805101000","апельсины",["Группа",fresh,"апельсины"])]
        for code, sugar, unit in [("2008301001","не содержащие добавок сахара","менее 2,5 кг"),
                                  ("2008301002","не содержащие добавок сахара","2,5 кг или более"),
                                  ("2008301003","содержащие добавки сахара","менее 2,5 кг")]:
            title = "в первичных упаковках нетто-массой " + unit
            source.append((code,title,["Группа",cooked,family,"не содержащие спиртовых добавок:",sugar,title]))
        ix = CatalogCandidateIndex(source,_positive_label)
        self.assertIsNone(ix.food_notes_source)
        self.assertEqual(ix.fruit_candidates("Дольки апельсина консервированные", "в воде")[0], [])
        ix.food_notes_source = "https://example.test/ch20.pdf#page=2"
        item = "Консервированные дольки апельсина"
        detail = "В воде без спиртовых добавок и без добавок сахара, сахар по доп. прим. 2: 9%, первичная упаковка нетто "
        for mass, expected in (("2499 г","2008301001"),("2,5 кг","2008301002")):
            rows,_,_ = find_candidates(None,item,detail+mass,ix)
            self.assertEqual([r["code"] for r in rows],[expected])
            self.assertTrue(rows[0]["needs_branch"])
        over,_,_ = find_candidates(None,item,detail.replace("9%", "9,01%")+"2000 г",ix)
        self.assertEqual([r["code"] for r in over],["2008301003"])
        source.extend([
            ("0805210000", "мандарины", ["Группа",fresh,"мандарины"]),
            ("2008301091", "мандарины и аналогичные гибриды цитрусовых", ["Группа",cooked,family,"не содержащие спиртовых добавок:",
             "содержащие добавки сахара:", "в первичной упаковке менее 2,5 кг:", "мандарины и аналогичные гибриды цитрусовых"]),
            ("2008301099", "прочие", ["Группа",cooked,family,"не содержащие спиртовых добавок:",
             "содержащие добавки сахара:", "в первичной упаковке менее 2,5 кг:", "прочие"])])
        species_index = CatalogCandidateIndex(source,_positive_label)
        species_index.food_notes_source = ix.food_notes_source
        for named, expected, rejected in (("апельсина","2008301099","2008301091"), ("мандарина","2008301091","2008301099")):
            shown,_,_ = find_candidates(None,"Дольки "+named+" консервированные",detail.replace("9%", "9,01%")+"2000 г",species_index)
            codes = [r["code"] for r in shown]
            self.assertIn(expected,codes)
            self.assertNotIn(rejected,codes)
        for facts in ("", "в сиропе", detail+"от 2 до 3 кг", detail+"1 кг с добавками сахара",
                      detail.replace("сахар по доп. прим. 2: 9%, ", "")+"2 кг",
                      detail.replace("нетто ", "")+"2,5 кг", detail.replace("нетто ", "массой ")+"2,5 кг",
                      detail.replace("нетто ", "брутто ")+"2,5 кг", detail.replace("9%", "105%")+"2 кг"):
            rows,_,q = find_candidates(None,item,facts,ix)
            self.assertEqual(rows,[])
            self.assertTrue(q)

    def test_liquid_milk_reads_both_fat_bounds_and_residual_capacity_from_source(self):
        heading = "Молоко и сливки, несгущенные и без добавления сахара или других подслащивающих веществ:"
        def milk(code, *path):
            return code,path[-1],["Молочная продукция",heading,*path]
        lower = "с содержанием жира более 1 мас.%, но не более 5 мас.%:"
        size = "в первичных упаковках нетто-объемом не более 1,8 л"
        ix = CatalogCandidateIndex([milk("0401200001",lower,"не более 2,8 мас.%:",size),
              milk("0401200002",lower,"не более 2,8 мас.%:","прочие"),
              milk("0401200003",lower,"более 2,8 мас.%:",size),
              milk("0401200004",lower,"более 2,8 мас.%:","прочие")],_positive_label)
        facts = "Питьевое несгущенное молоко обычного назначения, без добавления сахара и подсластителей, жирность "
        for fat,pack,code in [("2,8%","нетто 1,8 л","0401200001"),("2,801%","нетто 1801 мл","0401200004"),
                              ("1%","нетто 1 л",None),("5,01%","нетто 1 л",None),
                              ("2,7%","массой 1 л",None),("2,7%","нетто 1 кг",None),
                              ("2,7%","нетто-массой 1 л",None),("2,7%","массой нетто 1 л",None),
                              ("2,7%","нетто-объёмом 1 л","0401200001")]:
            rows,_,notice=find_candidates(None,"Молоко",facts+fat+", первичная упаковка "+pack,ix)
            self.assertEqual([r["code"] for r in rows],[code] if code else [])
            if code:
                self.assertTrue(rows[0]["needs_branch"])
            else:
                self.assertTrue(notice)

    def test_powder_requires_amount_and_additives_and_rejects_ingredient_replacement(self):
        label = "в порошке, гранулах или в других твердых видах, с содержанием жира не более 2 мас.%:"
        category = "Молоко и сливки, сгущенные или с добавлением сахара или других подслащивающих веществ:"
        group = "без добавления сахара или других подслащивающих веществ:"
        pack = "в первичных упаковках нетто-массой не более 3 кг"
        rows = [(code,container,["Молоко",category,label,sugar,container]) for code,sugar,container in [
            ("0402100001",group,pack),("0402100002",group,"прочие"),
            ("0402100003","прочие:",pack),("0402100004","прочие:","прочие")]]
        ix = CatalogCandidateIndex(rows,_positive_label)
        detail = "Сухое молоко обычного назначения, жирность 1,8%, без добавления сахара и подсластителей, первичная упаковка нетто 3000 г"
        for name,facts,expected in [
            ("Молоко сухое",detail.replace("обычного назначения", ""),"0402100001"),
            ("Молоко сухое",detail,"0402100001"),("Молоко сухое",detail.replace("3000","3001"),"0402100002"),
            ("Молоко сухое",detail.replace("без добавления","с добавлением"),"0402100003"),
            ("Молоко сухое",detail.replace("нетто","брутто"),None),
            ("Молоко сухое",detail.replace("нетто","нетто-объемом"),None),
            ("Молоко сухое",detail.replace("нетто","объёмом нетто"),None),
            ("Молоко сухое",detail.replace("нетто","массой нетто"),"0402100001"),("Напиток из молока",detail,None),
            ("Молоко с заменителем молочного жира",detail,None),("Молоко сухое","в порошке",None)]:
            found,_,_=find_candidates(None,name,facts,ix)
            self.assertEqual([x["code"] for x in found],[expected] if expected else [])

    def test_frozen_product_uses_milk_fat_and_keeps_overlapping_parent_branches(self):
        parent="Мороженое и прочие виды пищевого льда:"
        leaves=[("2105001100","не содержащие молочных жиров или содержащие менее 4 мас.% молочных жиров"),
                ("2105001200","4 мас.% или более, но менее 8 мас.%"),("2105001300","8 мас.% или более")]
        ix=CatalogCandidateIndex([(c,label,["Группа",parent,*([ "содержащие молочные жиры:"] if i else []),label])
                                  for i,(c,label) in enumerate(leaves)], _positive_label)
        for value,code in [("3,9%","2105001100"),("4%","2105001200"),("8%","2105001300")]:
            rows,_,_=find_candidates(None,"Мороженое молочное","массовая доля молочного жира "+value,ix)
            self.assertEqual([r["code"] for r in rows],[code])
        for name,facts in [("Мороженое молочное","общая жирность 2,5%"),("Фруктовый лед","без молочных ингредиентов, молочный жир 2%"),
                           ("Молоко","Мороженое молочное, молочный жир 2%")]:
            self.assertEqual(find_candidates(None,name,facts,ix)[0],[])

    def test_synonyms_need_positive_catalog_wording(self):
        rows = [
            ("8471300000", "вычислительные машины портативные", ["Группа", "машины вычислительные", "вычислительные машины портативные"]),
            ("8471800000", "приспособления прочие", ["Группа", "принадлежности (кроме портативных вычислительных машин)", "приспособления прочие"]),
            ("1234000000", "аксессуары", ["Группа", "аксессуары"]),
        ]
        index = CatalogCandidateIndex(rows, _positive_label)
        for term in ("лэптоп", "ноутбук", "laptop"):
            candidates, limited = index.search(term)
            self.assertEqual([c["code"] for c in candidates], ["8471300000"])
            self.assertFalse(limited)
            self.assertIn("→", candidates[0]["evidence"][0])
        for term in ("не ноутбук", "чехол для ноутбука", "оборудование модель XYZ123", "QZXunknown"):
            self.assertFalse(index.search(term)[0])

    def test_exact_product_title_keeps_homonyms_but_bare_qualifiers_do_not_override(self):
        name = "Механизм часовой"
        paths = [
            ("1011111111", name, ["Группа", "Карманные изделия", name]),
            ("1011111112", name, ["Группа", "Наручные изделия", name]),
            ("1011111113", "из стали", ["Группа", "Детали и механизмы часовые", "из стали"]),
        ]
        index = CatalogCandidateIndex(paths, _positive_label)
        found, _ = index.search(name.lower())
        self.assertEqual({x["code"] for x in found[:2]}, {"1011111111", "1011111112"})
        self.assertEqual(found[0]["evidence"], ["Точное наименование в справочнике"])
        self.assertTrue(narrow_candidates(found, [])[1])
        material, _ = index.search("из стали")
        self.assertTrue(all("Точное наименование в справочнике" not in x["evidence"] for x in material))

    def test_tree_question_uses_all_homonyms_before_limiting_display(self):
        name = "Автомобили специального назначения"
        rows = [
            (f"870300{i:04d}", name, ["Группа", f"Ветвь {i // 10}", name])
            for i in range(53)
        ]
        index = CatalogCandidateIndex(reversed(rows), _positive_label)
        found, limited = index.search(name)
        self.assertFalse(limited)
        self.assertEqual([x["code"] for x in found], [r[0] for r in rows])
        _, question = narrow_candidates(found, [])
        self.assertEqual(len(question["options"]), 6)
        last_branch = next(x["value"] for x in question["options"] if x["label"] == "Ветвь 5")
        after, _ = narrow_candidates(found, [last_branch])
        self.assertEqual([x["code"] for x in after], [r[0] for r in rows[-3:]])

    def test_attested_fleeting_vowel_and_adjectival_case_in_a_different_product(self):
        title = "Зажимы, имеющие подвижной ремень"
        index = CatalogCandidateIndex([("1234567890", title, ["Группа", title])], _positive_label)
        results, limited = index.search("Зажимы с подвижным ремнем")
        self.assertEqual([r["code"] for r in results], ["1234567890"])
        self.assertFalse(limited)
        self.assertIn("ремнем → ремень", results[0]["evidence"])

    def test_same_product_under_complementary_composition_parents_requires_its_own_answer(self):
        title = "Средства технические"
        material = "компонент полимерный"
        root = ["Группа", "Составы, кроме смесей с долей 70 мас.% или более"]
        codes = ["1000000001", "1000000002"]
        rows = [(c, title, [*root, name, title]) for c, name in zip(codes, ["содержащие " + material, "прочие"])]
        index = CatalogCandidateIndex(rows, _positive_label)
        for pct, expected in (("0", codes[1:]), ("69,9", codes[:1]), ("70", []), ("101", [])):
            query = f"{title}; состав: {material} — {pct} мас.%"
            result, _, _ = find_candidates(None, query, "", index)
            self.assertEqual([x["code"] for x in result], expected)
            if result:
                _, q = narrow_candidates(result, [], purpose_scope="first")
                self.assertTrue(result[0]["needs_branch"])
                with self.assertRaisesRegex(Exception, "Ответ не соответствует"):
                    narrow_candidates(result, [q["options"][0]["value"]], purpose_scope="second")
                conflicting = material + (" — 15 мас.%" if pct == "0" else " — 0 мас.%")
                self.assertFalse(find_candidates(None, query, conflicting, index)[0])
        self.assertFalse(find_candidates(None, title + "; состав: доля неизвестна", "", index)[0])
        for value in ("70", "101", "10"):
            doc = title + "; состав: " + material + " — " + value + " мас.%"
            self.assertFalse(find_candidates(None, doc, material + " — 15 мас.%", index)[0])
        unknown = title + "; состав: доля неизвестна"
        self.assertEqual([row["code"] for row in find_candidates(None, unknown, material + " — 15 мас.%", index)[0]], codes[:1])
        known = title + "; состав: " + material + " — 15 мас.%"
        for equivalent in (material + ": 15,0 мас.%", material.upper() + "  =  15.00 мас %", material + " – 15 мас.%"):
            self.assertEqual([r["code"] for r in find_candidates(None, known, equivalent, index)[0]], codes[:1])
        for contrary in (material + ": 16 мас.%", "другой компонент: 15 мас.%", "наверное 15%"):
            self.assertFalse(find_candidates(None, known, contrary, index)[0])
        self.assertEqual([r["code"] for r in find_candidates(None, title + "; состав: не установлено",
                                                              material + ": 15 мас.%", index)[0]], codes[:1])
        ambiguous, _, _ = find_candidates(None, title, "", index)
        self.assertEqual({x["code"] for x in ambiguous}, set(codes))
        self.assertTrue(all(x["needs_branch"] for x in ambiguous))

    def test_edition_split_requires_physical_parent_and_either_saved_path_or_exact_subject(self):
        parent = ["Группа", "Полотна промышленные, кроме сеток:"]
        children = [("1234567891", "для упаковки"), ("1234567899", "прочие")]
        index = CatalogCandidateIndex([(c, label, [*parent, label]) for c, label in children], _positive_label)
        index.terminal_children["123456789"] = [c for c, _ in children]
        found = index.split_candidates("1234567890", {"path": ["Группа", "Полотна промышленные, кроме сеток"]}, "Сырьё")
        self.assertEqual([r["code"] for r in found], [c for c, _ in children])
        self.assertEqual(index.split_candidates("1234567890", None, "полотна промышленные"), found)
        self.assertFalse(index.split_candidates("1234567890", None, "части для полотна"))
        self.assertFalse(index.split_candidates("1234567890", {"path":["Группа", "Другая позиция"]}, "полотна промышленные"))
        self.assertFalse(index.split_candidates("1234567880", None, "полотна промышленные"))
        self.assertFalse(index.split_candidates("1234567892", None, "полотна промышленные"))

    def test_grape_juice_requires_measured_alcohol_and_net_mass_value(self):
        heading = ["Группа", "Соки", "виноградный сок:", "с числом Брикса не более 30:"]
        paths = [("2009617771", heading + ["стоимостью, не превышающей 18 евро за 100 кг нетто-массы"]),
                 ("2009617772", heading + ["стоимостью, превышающей 18 евро за 100 кг нетто-массы:", "в упаковках объемом не более 0,35 л, для детского питания"]),
                 ("2009617773", heading + ["стоимостью, превышающей 18 евро за 100 кг нетто-массы:", "прочий:", "прочий"])]
        index = CatalogCandidateIndex([(code, path[-1], path) for code, path in paths], _positive_label)
        facts = ("Несброженный сок прямого отжима без добавки спирта, для детского питания. "
                 "Спирт 0,5 об.% при 20 °C, Брикс 30 при 20 °C, стоимость 18,01 евро за 100 кг нетто, бутылка 350 мл")
        for old, new, expected in [("350 мл", "350 мл", ["2009617772"]), ("350 мл", "351 мл", ["2009617773"]),
                                   ("18,01 евро","18 евро",["2009617771"]), ("0,5 об.%", "0,51 об.%", []),
                                   ("за 100 кг нетто","за поставку",[]), ("при 20 °C", "при 21 °C", [])]:
            matches, _, _ = find_candidates(None, "Виноградный сок", facts.replace(old, new), index)
            self.assertEqual([r["code"] for r in matches],expected)
            if matches:
                self.assertTrue(narrow_candidates(matches, [])[1])

        from app.services.local_catalog_candidates import _BEVERAGE_NOTES
        for absent in ("за партию", "за 100 кг брутто", "за всю поставку"):
            matches, _, notice = find_candidates(None, "Виноградный сок", facts.replace("за 100 кг нетто", absent), index)
            self.assertEqual(matches, [])
            self.assertIn("по документам на эту партию", notice)
            self.assertEqual(_BEVERAGE_NOTES[notice][2], 32)

    def test_still_wine_uses_primary_container_and_measured_branch_properties(self):
        root = ["Группа", "Вина виноградные", "вина прочие:"]
        rows = []
        for code, size in [("2204217771","2 л или менее"), ("2204227771","более 2 л, но не более 10 л")]:
            path = root + ["в сосудах емкостью " + size + ":", "прочие:", "прочие:", "прочие:", "белые"]
            rows.append((code,path[-1],path))
        index = CatalogCandidateIndex(rows, _positive_label)
        name = "Белое купажное вино из свежего винограда, без сортового обозначения и PDO/PGI. Производство вне ЕС"
        facts = ("Брожение завершено, без добавки спирта, спирт 12 об.% при 20 °C, общий сухой экстракт 25 г/л. "
                 "Винтовая крышка, избыточное давление CO₂ 0,9 бар при 20 °C, бутылка 2 л")
        for old,new,expected in [("2 л","2 л",["2204217771"]), ("2 л","2,01 л",["2204227771"]), ("2 л","11 л",[]),
                                 ("0,9 бар","1 бар",[]),("25 г/л","91 г/л",[]),("бутылка","коробка",[]),
                                 ("Винтовая крышка","Грибовидная пробка",[])]:
            matches, _, _ = find_candidates(None, name, facts.replace(old,new),index)
            self.assertEqual([r["code"] for r in matches],expected)
        self.assertFalse(find_candidates(None, "Виноградный напиток", "", index)[0])
        self.assertIsNone(index.beverage_candidates("Конфеты с виноградным соком",facts))

    def test_fabric_for_curtains_is_not_a_finished_article(self):
        curtain = ["Группа", "Готовые изделия", "Занавеси и шторы", "прочие:", "из синтетических нитей:", "прочие"]
        roll = ["Группа", "Ткани", "содержащие 85 мас.% или более нетекстурированных полиэфирных нитей:", "напечатанные"]
        index = CatalogCandidateIndex([("6303997771", curtain[-1], curtain), ("5407997772",roll[-1],roll)], _positive_label)
        facts = "Готовая внутренняя штора с подшитыми краями, тканая, 100% полиэстер"
        matches, _, _ = find_candidates(None, "Штора", facts, index)
        self.assertEqual([r["code"] for r in matches], ["6303997771"])
        self.assertTrue(narrow_candidates(matches, [])[1])
        self.assertFalse(find_candidates(None, "Ткань для штор", facts, index)[0])
        self.assertFalse(find_candidates(None, "Штора", facts + "; требует подгибки перед навешиванием", index)[0])
        fabric = "ширина 90 см, обычные нити, без покрытия, 85% нетекстурированных полиэфирных комплексных нитей, напечатанная"
        matches, _, _ = find_candidates(None, "Декоративная ткань в рулоне", fabric, index)
        self.assertEqual([r["code"] for r in matches], ["5407997772"])
        for wrong in (fabric.replace("85%", "84,99%"),fabric.replace("90 см","30 см"),fabric + ", высокие показатели высокой прочности"):
            self.assertFalse(find_candidates(None, "Декоративная ткань в рулоне", wrong, index)[0])

    def test_flexible_single_sided_plastic_coating_requires_its_observed_properties(self):
        path = ["Группа", "Материалы", "полиуретаном:", "с покрытием или дублированные"]
        index = CatalogCandidateIndex([("5903997771",path[-1],path)], _positive_label)
        subject = "Ткань с покрытием"
        facts = "тканая основа, сплошное видимое одностороннее покрытие полиуретаном, не кордная; гибкая на цилиндре 7 мм при 15 °C, без стежки"
        self.assertEqual([r["code"] for r in find_candidates(None,subject,facts,index)[0]],["5903997771"])
        for a,b in [("15 °C","14 °C"),("видимое", "невидимое"),("7 мм","8 мм"),("сплошное","частичное"),
                    ("одностороннее","двустороннее"),("без стежки","стеганая"),("полиуретаном","ПВХ"),
                    ("покрытие полиуретаном","покрытие; полиуретан отсутствует"),
                    ("покрытие полиуретаном","покрытие акрилом; полиуретан используется только для транспортной упаковки")]:
            self.assertFalse(find_candidates(None, subject, facts.replace(a,b), index)[0],b)

    def test_canonical_name_does_not_jump_to_a_mixture_mention(self):
        title = "Мед натуральный"
        sugar = "Прочие сахара; искусственный мед, смешанный или не смешанный с натуральным медом"
        index = CatalogCandidateIndex([
            ("0409000000", title, ["Группа", title]),
            ("1702908000", "сироп инулина", ["Группа", sugar, "сироп инулина"]),
        ], _positive_label)
        hits, _ = index.search("Мёд натуральный")
        self.assertEqual([c["code"] for c in hits], ["0409000000"])

    def test_trade_alias_requires_actual_components_and_explicit_full_path(self):
        sports = "Обувь спортивная"
        textile = "Обувь с верхом из текстильных материалов и подошвой из резины"
        leather = "Обувь с верхом из натуральной кожи и подошвой из резины"
        rows = [
            ("6404110000", sports, ["Обувь", textile, sports]),
            ("6403190000", "прочая", ["Обувь", leather, sports, "прочая"]),
            ("6403120000", "ботинки лыжные", ["Обувь", leather, sports, "ботинки лыжные"]),
        ]
        index = CatalogCandidateIndex(rows, _positive_label)
        candidates, _, _ = find_candidates(None, "Мужские кроссовки", "", index)
        for wording in ("Мужские кроссовки", "Спортивная обувь", "Обувь спортивная"):
            candidates, _, _ = find_candidates(None, wording, "", index)
            self.assertEqual([c["code"] for c in candidates], ["6404110000", "6403190000"])
            self.assertTrue(all(c["needs_branch"] for c in candidates))
        _, question = narrow_candidates(candidates, [])
        selected = next(o["value"] for o in question["options"] if o["label"] == textile)
        narrowed, confirm = narrow_candidates(candidates, [selected])
        self.assertTrue(narrowed[0]["needs_branch"])
        self.assertIn(sports, confirm["options"][0]["label"])
        narrowed, done = narrow_candidates(candidates, [selected, confirm["options"][0]["value"]])
        self.assertIsNone(done)
        self.assertFalse(narrowed[0]["needs_branch"])
        opposite, _, _ = find_candidates(None, "Кроссовки", "с верхом из резины и подошвой из текстильных материалов", index)
        self.assertFalse(opposite)
        self.assertNotIn("мужск", _positive_label("Обувь, которая не может быть идентифицирована как мужская или женская"))

    def test_simple_heading_names_whole_product_instead_of_accessories_and_raw_materials(self):
        heading = "Зонты и солнцезащитные зонты (включая зонты-трости):"
        rows = [
            ("6601910000", "имеющие раздвижной стержень", ["Группа", heading, "прочие:", "имеющие раздвижной стержень"]),
            ("6601100000", "садовые зонты", ["Группа", heading, "садовые зонты"]),
            ("6603200000", "каркасы для зонтов", ["Группа", "Части и принадлежности", "каркасы для зонтов"]),
            ("4404100001", "прочие", ["Группа", "Древесина для производства зонтов", "прочие"]),
        ]
        index = CatalogCandidateIndex(rows, _positive_label)
        for wording in ("Зонт", "Зонты"):
            matches, _, _ = find_candidates(None, wording, "", index)
            self.assertEqual([r["code"] for r in matches], ["6601910000", "6601100000"])
            self.assertTrue(all(r["needs_branch"] for r in matches))

    def test_single_property_needs_the_product_before_offering_a_code(self):
        prop = "полотняного переплетения"
        rows = [
            ("1111111111", prop, ["Группа", "шелковые ткани", prop]),
            ("2222222222", prop, ["Группа", "хлопковые ткани", prop]),
        ]
        index = CatalogCandidateIndex(rows, _positive_label)
        for property_only in (prop, "низкой плотности", "из шелка"):
            found, limited, notice = find_candidates(None, property_only, "", index)
            self.assertEqual((found, limited, notice), ([], False, PRODUCT_KIND_QUESTION))
        results, _, _ = find_candidates(None, prop, "шелковые ткани", index)
        self.assertEqual([r["code"] for r in results], ["1111111111"])

    def test_material_clarifies_the_original_product_instead_of_another_kind(self):
        title = "отходы и лом"
        magnesium = "Магний и изделия из него, включая отходы и лом"
        rows = [
            ("8104200000", title, ["Металлы", magnesium, title]),
            ("8101970000", title, ["Металлы", "Вольфрам и изделия из него", title]),
            ("8104110000", "необработанный магний с содержанием магния", ["Металлы", magnesium, "необработанный магний с содержанием магния"]),
        ]
        index = CatalogCandidateIndex(rows, _positive_label)
        for form in ("магний", "магния", "из магния"):
            found, _, _ = find_candidates(None, title, form, index)
            self.assertEqual([c["code"] for c in found], ["8104200000"])
        found, _, _ = find_candidates(None, title, "из вольфрама", index)
        self.assertEqual([c["code"] for c in found], ["8101970000"])

    def test_question_uses_real_common_codeless_path(self):
        rows = [{"code":"1111111111", "path":["Группа","Начинки плодовые","с сахаром"]},
                {"code":"1111111112", "path":["Группа","Начинки плодовые","остальные"]}]
        _, question=narrow_candidates(rows,[])
        self.assertIn("Начинки плодовые", question["text"])
        self.assertEqual([x["label"] for x in question["options"]],["с сахаром","остальные"])
        result,_=narrow_candidates(rows,[question["options"][1]["value"]])
        self.assertEqual([x["code"] for x in result],["1111111112"])

    def test_export_is_owned_and_formula_like_descriptions_stay_text(self):
        with TemporaryDirectory() as state:
            root=FastAPI()
            root.include_router(auth, prefix="/api/auth")
            root.include_router(pilot_invoice_router(Path("unused"),lambda:None,Path(state)))
            with TestClient(root) as client:
                self.assertEqual(client.get("/api/local-invoice/drafts/no-id/export.xlsx").status_code,401)
                login_declarant(client)
                item=client.post("/api/local-invoice/drafts",json={"description":'=SUM(1,2)'}).json()
                url="/api/local-invoice/drafts/"+item["draft_id"]+"/export.xlsx"
                response=client.get(url)
                self.assertEqual(response.status_code,200)
                with ZipFile(io.BytesIO(response.content)) as package:
                    self.assertFalse(any(x.startswith("xl/externalLinks/") for x in package.namelist()))
                    self.assertNotIn(b"<f>",package.read("xl/worksheets/sheet1.xml"))
                book=load_workbook(io.BytesIO(response.content),read_only=True)
                cells=list(book.active.rows)[1]
                self.assertEqual((cells[0].value,cells[0].data_type),("=SUM(1,2)","s"))
                self.assertIsNone(cells[3].value)
                self.assertEqual(cells[5].value,"Ожидает выбора")
                book.close()
                login_admin(client)
                self.assertEqual(client.get(url).status_code,404)
                self.assertEqual(client.post(url.replace("export.xlsx","candidates")).status_code,404)
