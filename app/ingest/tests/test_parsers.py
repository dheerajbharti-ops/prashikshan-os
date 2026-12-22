import csv
import io
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from ingest.kinds import KINDS
from ingest.parsers import PARSERS, decode_bytes, parse_activities, parse_date, parse_leave, parse_roster, \
    parse_students, parse_syllabus, parse_training_plan

SAMPLES = Path(settings.BASE_DIR) / "sample_data"


def errors_for(result, column):
    return [e for e in result.errors if e["column"] == column]


class ReadingTests(SimpleTestCase):
    def test_good_file(self):
        r = parse_students("batch_code,username,display_name,external_id\nB1,meera,Meera J,ST-1\n")
        self.assertEqual(r.errors, [])
        self.assertEqual(r.rows, [{"line": 2, "values": {"batch_code": "B1", "username": "meera",
                                                        "display_name": "Meera J", "external_id": "ST-1"}}])

    def test_bom_tabs_and_loose_headers(self):
        text = "﻿Batch Code\tUser-Name\tDISPLAY NAME\textra\r\nB1\tmeera\tMeera\tignored\r\n"
        r = parse_students(text)
        self.assertEqual(r.errors, [])
        self.assertEqual(r.rows[0]["values"]["username"], "meera")

    def test_bytes_in_windows_encoding(self):
        text = decode_bytes("username,display_name\nzoe,Zoë\n".encode("cp1252"))
        self.assertIn("Zoë", text)

    def test_missing_required_column(self):
        r = parse_students("batch_code,display_name\nB1,Meera\n")
        self.assertEqual(r.rows, [])
        self.assertEqual(r.errors[0]["column"], "username")
        self.assertIn("a column headed “username”", r.errors[0]["expected"])

    def test_empty_file_and_header_only(self):
        self.assertIn("header row", parse_students("").errors[0]["expected"])
        self.assertIn("at least one row", parse_students("batch_code,username\n").errors[0]["expected"])

    def test_blank_rows_are_skipped_but_counted(self):
        r = parse_students("batch_code,username\n\nB1,ann\n,\nB1,bob\n")
        self.assertEqual([row["line"] for row in r.rows], [3, 5])

    def test_required_cell_and_bad_username(self):
        r = parse_students("batch_code,username\nB1,\nB1,two words\n")
        self.assertEqual(len(r.errors), 2)
        self.assertEqual(r.errors[0]["line"], 2)
        self.assertEqual(r.errors[0]["found"], "nothing")
        self.assertIn("no spaces", r.errors[1]["expected"])

    def test_messages_are_plain(self):
        r = parse_training_plan("batch_code,course_code,start_date,end_date\nB1,C1,someday,2026-01-01\n")
        e = errors_for(r, "start_date")[0]
        self.assertEqual(e["found"], "someday")
        self.assertIn("2026-03-16", e["expected"])
        for error in r.errors:
            self.assertNotIn("Traceback", error["expected"])


class DateTests(SimpleTestCase):
    def test_formats(self):
        for text in ("2026-03-16", "16-03-2026", "16/03/2026", "16.03.2026"):
            self.assertEqual(parse_date(text).isoformat(), "2026-03-16", text)
        self.assertIsNone(parse_date("03/31/2026"))

    def test_dates_shown_normalised(self):
        r = parse_leave("username,start_date,end_date\nann,01/04/2026,03-04-2026\n")
        self.assertEqual(r.rows[0]["values"]["start_date"], "2026-04-01")
        self.assertEqual(r.rows[0]["values"]["end_date"], "2026-04-03")

    def test_end_before_start(self):
        r = parse_leave("username,start_date,end_date\nann,2026-04-05,2026-04-01\n")
        self.assertIn("on or after the start date", errors_for(r, "end_date")[0]["expected"])


class KindTests(SimpleTestCase):
    def test_training_plan(self):
        r = parse_training_plan("batch_code,course_code,start_date,end_date,strength,senior_instructor,assistant_instructor\n"
                                "B1,SCI07,2026-01-05,2026-01-23,abc,ann,ann\n")
        self.assertIn("whole number", errors_for(r, "strength")[0]["expected"])
        self.assertIn("different person", errors_for(r, "assistant_instructor")[0]["expected"])

    def test_roster(self):
        r = parse_roster("username,display_name,department,qualified_domains,prep_pct\nann,Ann,acad,sci; sst,\n")
        self.assertEqual(r.errors, [])
        v = r.rows[0]["values"]
        self.assertEqual(v["department"], "ACAD")
        self.assertEqual(v["qualified_domains"], ["SCI", "SST"])
        self.assertIsNone(v["prep_pct"])
        bad = parse_roster("username,display_name,max_periods_per_week\nann,Ann,500\n")
        self.assertIn("0 to 80", bad.errors[0]["expected"])

    def test_leave_status_words(self):
        r = parse_leave("username,start_date,end_date,status\nann,2026-01-01,2026-01-02,On a course\n"
                        "bob,2026-01-01,2026-01-02,\ncat,2026-01-01,2026-01-02,holiday\n")
        self.assertEqual([row["values"]["status"] for row in r.rows], ["course_away", "leave"])
        self.assertEqual(errors_for(r, "status")[0]["line"], 4)

    def test_activities(self):
        r = parse_activities("title,category,start_date,start_time,end_time\nTalk,Guest talk,2026-05-09,10.00,0930\n")
        self.assertIn("after the start time", errors_for(r, "end_time")[0]["expected"])
        ok = parse_activities("title,category,start_date,start_time\nTalk,Guest talk,2026-05-09,9:30\n")
        self.assertEqual(ok.rows[0]["values"]["end_date"], "2026-05-09")
        self.assertEqual(ok.rows[0]["values"]["start_time"], "09:30")
        self.assertIn("09:30", parse_activities("title,category,start_date,start_time\nT,C,2026-05-09,25:00\n")
                      .errors[0]["expected"])


class SyllabusTests(SimpleTestCase):
    HEAD = "course_code,version,week,day,domain,topic,t,d,p,e\n"

    def test_csv_with_short_period_headers_and_auto_order(self):
        r = parse_syllabus(self.HEAD + "sci07,2026,1,1,sci,Intro,2,1,0,0\nSCI07,2026,1,1,SCI,Knives,,,3,\n"
                                       "SCI07,2026,1,2,SCI,Stations,1,0,0,0\n")
        self.assertEqual(r.errors, [])
        self.assertEqual([row["values"]["order"] for row in r.rows], [1, 2, 1])
        self.assertEqual(r.rows[1]["values"]["practical"], 3)
        self.assertEqual(r.rows[1]["values"]["theory"], 0)
        self.assertEqual(r.rows[0]["values"]["domain"], "SCI")

    def test_markdown_table(self):
        text = (
            "| course_code | version | week | day | domain | topic | theory | practical |\n"
            "|---|---|:---:|---|---|---|---|---|\n"
            "| SCI07 | 2026 | 1 | 1 | SCI | Nutrition in plants | 2 | 1 |\n"
            "| SCI07 | 2026 | 1 | 2 | SCI | Stations | 3 | 0 |\n"
        )
        r = parse_syllabus(text)
        self.assertEqual(r.errors, [])
        self.assertEqual(len(r.rows), 2)
        self.assertEqual(r.rows[0]["values"]["topic"], "Nutrition in plants")
        self.assertEqual(r.rows[1]["line"], 3)

    def test_bad_day_week_and_duplicate_order(self):
        r = parse_syllabus("course_code,version,week,day,domain,topic,order\n"
                           "C,1,0,9,SCI,X,\nC,1,1,1,SCI,A,1\nC,1,1,1,SCI,B,1\n")
        self.assertEqual({e["column"] for e in r.errors if e["line"] == 2}, {"week", "day"})
        self.assertIn("not used by an earlier row", errors_for(r, "order")[0]["expected"])
        self.assertEqual(len(r.rows), 1)

    def test_tab_separated(self):
        r = parse_syllabus(self.HEAD.replace(",", "\t") + "C\t1\t1\t1\tNET\tTopic, with comma\t1\t0\t0\t0\n")
        self.assertEqual(r.rows[0]["values"]["topic"], "Topic, with comma")


class SampleFileTests(SimpleTestCase):
    def test_templates_match_the_column_guide_and_samples_parse(self):
        for key, kind in KINDS.items():
            with open(SAMPLES / kind.template_file, encoding="utf-8") as fh:
                header = next(csv.reader(fh))
            required = [c.name for c in kind.columns if c.required]
            self.assertTrue(set(required) <= set(header), key)
            self.assertTrue(set(header) <= set(kind.column_names), key)
            result = PARSERS[key]((SAMPLES / kind.sample_file).read_text(encoding="utf-8"))
            self.assertEqual(result.errors, [], key)
            self.assertTrue(result.rows, key)


class HeadingTests(SimpleTestCase):
    """Nothing in a file is dropped without saying so."""

    def test_misspelt_optional_headings_are_listed_with_the_closest_name(self):
        from ingest.parsers import parse_roster

        r = parse_roster("username,display_name,qualified_domain,max_period_per_week\nkiran.das,Kiran Das,SCI,20\n")
        self.assertEqual(r.errors, [])
        found = {u["heading"]: u["suggestion"] for u in r.unknown}
        self.assertEqual(found, {"qualified_domain": "qualified_domains", "max_period_per_week": "max_periods_per_week"})

    def test_a_heading_nothing_like_a_column_is_listed_without_a_guess(self):
        from ingest.parsers import parse_roster

        r = parse_roster("user,name,job\nkiran.das,Kiran Das,Trainer\n")
        self.assertEqual(r.unknown, [{"heading": "job", "suggestion": "", "repeats": ""}])

    def test_known_headings_and_other_accepted_names_are_not_reported(self):
        from ingest.parsers import parse_roster

        r = parse_roster("User Name,Full-Name,dept,,\nkiran.das,Kiran Das,ACAD,,\n")
        self.assertEqual(r.unknown, [])
        self.assertEqual(len(r.rows), 1)

    def test_a_repeated_column_is_reported(self):
        from ingest.parsers import parse_roster

        r = parse_roster("username,user,display_name\nkiran.das,kd,Kiran Das\n")
        self.assertEqual(r.unknown, [{"heading": "user", "suggestion": "", "repeats": "username"}])
        self.assertEqual(r.rows[0]["values"]["username"], "kiran.das")

    def test_missing_required_column_is_an_error_that_names_it_and_the_misspelling(self):
        from ingest.parsers import parse_roster

        r = parse_roster("usernme,display_name\nkiran.das,Kiran Das\n")
        self.assertEqual(r.rows, [])
        self.assertEqual(r.errors[0]["column"], "username")
        self.assertIn("usernme", r.errors[0]["found"])
        self.assertIn("required", r.errors[0]["expected"])

    def test_semicolons_between_columns_are_read(self):
        from ingest.parsers import parse_roster

        r = parse_roster('username;display_name;qualified_domains\nkiran.das;Kiran Das;"SCI;SST"\nlee.w;Lee W;SCI,HIN\n')
        self.assertEqual(r.errors, [])
        self.assertEqual(r.rows[0]["values"]["qualified_domains"], ["SCI", "SST"])
        self.assertEqual(r.rows[1]["values"]["qualified_domains"], ["SCI", "HIN"])

    def test_templates_carry_one_marked_example_row_that_is_left_out_on_import(self):
        from ingest.parsers import EXAMPLE_MARK

        for key, kind in KINDS.items():
            text = (SAMPLES / kind.template_file).read_text(encoding="utf-8")
            rows = list(csv.reader(text.splitlines()))
            self.assertEqual(len(rows), 2, key)
            self.assertTrue(rows[1][0].startswith(EXAMPLE_MARK + " "), key)
            rows[1][0] = rows[1][0][len(EXAMPLE_MARK):].strip()
            self.assertEqual(rows[1], [c.example for c in kind.columns], key)
            result = PARSERS[key](text)
            self.assertEqual(result.example_rows, [2], key)
            self.assertEqual(result.rows, [], key)

    def test_a_real_row_with_the_same_values_as_the_example_is_imported(self):
        """Only the mark leaves a row out: never what the row says."""
        for key, kind in KINDS.items():
            header = ",".join(c.name for c in kind.columns)
            buffer = io.StringIO()
            csv.writer(buffer, lineterminator="\n").writerow([c.example for c in kind.columns])
            result = PARSERS[key](header + "\n" + buffer.getvalue())
            self.assertEqual(result.errors, [], key)
            self.assertEqual(result.example_rows, [], key)
            self.assertEqual(len(result.rows), 1, key)

    def test_no_row_of_a_filled_example_file_is_left_out(self):
        for key, kind in KINDS.items():
            text = (SAMPLES / kind.sample_file).read_text(encoding="utf-8")
            data_rows = [r for r in list(csv.reader(text.splitlines()))[1:] if any(r)]
            result = PARSERS[key](text)
            self.assertEqual(result.example_rows, [], key)
            self.assertEqual(len(result.rows), len(data_rows), key)

    def test_the_mark_ignores_capitals_and_spacing_and_the_row_is_reported(self):
        from ingest.parsers import parse_roster

        r = parse_roster("username,display_name\n#  Example: asha.verma,Asha Verma\nkiran.das,Kiran Das\n")
        self.assertEqual(r.example_rows, [2])
        self.assertEqual([row["values"]["username"] for row in r.rows], ["kiran.das"])

    def test_leave_kind_error_uses_words_and_accepts_the_sites_own_labels(self):
        from ingest.parsers import parse_leave

        r = parse_leave("username,start_date,end_date,status\na.b,2026-04-06,2026-04-08,holiday\n")
        self.assertIn("{term:leave.duty_away}", r.errors[0]["expected"])
        ok = parse_leave("username,start_date,end_date,status\na.b,2026-04-06,2026-04-08,Training Away\n",
                         leave_words={"Training away": "course_away"})
        self.assertEqual(ok.rows[0]["values"]["status"], "course_away")
