import time
import unittest

from app.auto_grade import grade_locally, same_value

SAME = [
    ("5 cm²", "5 cm2"), ("5 cm²", "5cm^2"), ("$5\\text{ cm}^{2}$", "5 cm²"), ("12 m³", "12 m3"),
    ("3,5", "3.5"), ("3,50", "3,5"), ("3{,}5", "3,5"), ("0,125", "0.125"), ("5,0", "5"),
    ("$\\frac{1}{2}$", "1/2"), ("$\\dfrac{3}{4}$", "3 / 4"), ("\\frac12", "1/2"), ("$-\\frac{1}{2}$", "−1/2"),
    ("$2\\frac{1}{2}$", "2 1/2"), ("2½", "2 1/2"), ("\\frac{1+2}{3}", "(1 + 2)/3"),
    ("−7", "-7"), ("– 7", "-7"), ("16 cm", "16cm"), ("  16   cm. ", "16 cm"), ("x = 5", "x=5"),
    ("Hình Vuông", "hình vuông"), ("2 × 3", "2 \\cdot 3"), ("50 %", "50%"), ("50\\%", "50%"),
    ("5²", "5^2"), ("$5^{12}$", "5^12"), ("\\sqrt{2}", "√2"), ("90^\\circ", "90°"), ("1.000", "1.000"),
    ("１２", "12"), ("$x^{2}+1$", "x² + 1"),
]
DIFFERENT = [
    ("5²", "52"), ("52", "5²"), ("2/4", "1/2"), ("$\\frac{1}{2}$", "2/4"), ("1.000", "1,000"), ("1000", "1.000"),
    ("1", "1,000"), ("2,5", "2.500"), ("$2\\frac{1}{2}$", "21/2"), ("2½", "21/2"), ("5", "x = 5"),
    ("16 cm", "16"), ("16 cm", "16 dm"), ("5 cm²", "5 cm"), ("x²", "x2"), ("1, 2", "1,2"), ("1; 2", "1.2"),
    ("$5^{2}3$", "5^23"), ("\\sqrt{2}3", "√23"), ("$\\frac{1}{2}3$", "1/23"), ("\\frac{1}{2x}", "1/2x"),
    ("x^\\frac{1}{2}", "x^1/2"), ("10₂", "102"), ("1.234,5", "1234.5"), ("-3", "3"), ("$$", "$"), ("2 3", "23"),
]


class AutoGradeTests(unittest.TestCase):
    def test_equivalent_spelling_is_correct_both_ways(self):
        for left, right in SAME:
            for kind in ("fill_blank", "short_answer"):
                with self.subTest(left=left, right=right, kind=kind):
                    self.assertEqual(grade_locally(kind, left, right), "correct")
                    self.assertEqual(grade_locally(kind, right, left), "correct")

    def test_anything_uncertain_goes_to_the_model_and_is_never_marked_wrong(self):
        for left, right in DIFFERENT:
            for kind in ("fill_blank", "short_answer"):
                with self.subTest(left=left, right=right, kind=kind):
                    self.assertIsNone(grade_locally(kind, left, right))

    def test_multiple_choice_is_always_decided_by_label(self):
        for answer, student, expected in (
            ("B", "B", "correct"), ("B", "b", "correct"), (" b ", "B", "correct"),
            ("B", "C", "incorrect"), ("B", "E", "incorrect"), ("B", "", "incorrect"),
        ):
            with self.subTest(answer=answer, student=student):
                self.assertEqual(grade_locally("multiple_choice", answer, student), expected)
        # Đáp án của đề bị hỏng: không được lấy đó làm chuẩn để chấm sai.
        self.assertIsNone(grade_locally("multiple_choice", "3/4", "B"))

    def test_blank_is_incorrect_and_written_always_needs_review(self):
        for kind in ("multiple_choice", "fill_blank", "short_answer", "written"):
            for blank in ("", "  \n\t "):
                self.assertEqual(grade_locally(kind, "5", blank), "incorrect")
        self.assertIsNone(grade_locally("written", "5", "5"))
        self.assertIsNone(grade_locally("unknown_type", "5", "5"))

    def test_same_value_only_when_certain(self):
        for pair in (("3/4", "6/8"), ("1/2", "0,5"), ("3/2", "1 1/2"), ("$\\frac{3}{2}$", "1½"), ("300 m²", "300,0 m2"),
                     ("-1/2", "-2/4"), ("2,5 kg", "5/2kg")):
            with self.subTest(pair=pair):
                self.assertTrue(same_value(*pair))
        for pair in (("3/4", "3/5"), ("16 cm", "16"), ("16 cm", "16 m"), ("1000", "1.000"), ("1", "1.000"), ("3/4", "6/0"),
                     ("3/4", "6/8 + 1"), ("12", "3*4"), ("x", "x"), ("", ""), ("5", "5^2"), ("300 m²", "300 m³"), ("-1/2", "1/2")):
            with self.subTest(pair=pair):
                self.assertFalse(same_value(*pair))
        started = time.monotonic()
        for text in ("1" * 5000, "1 " * 2500, "1/" * 2500, "a" * 5000, "1" + " " * 4998 + "x"):
            same_value("3/4", text)
        self.assertLess(time.monotonic() - started, 1)

    def test_hostile_input_stays_fast(self):
        for text in ("\\frac{" * 800, "^{" * 1600, "1," * 2500, " " * 4000 + "x", "((((" * 1200, "\\frac{\\frac{1}{2}}{3}" * 200):
            self.assertIsNone(grade_locally("short_answer", "5", text[:5000]))


if __name__ == "__main__":
    unittest.main()
