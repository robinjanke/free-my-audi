"""Check the diagnostic folder name against the CL35 selection SQL model.

This verifies the proposed read-only selection difference on host SQLite. It
does not reproduce USB indexing or the original media process.
"""

import json
from pathlib import Path, PurePosixPath
import sqlite3
import unittest


MANIFEST = Path(__file__).resolve().parents[1] / "assets" / "manifest.json"


class SqlSelectionProbeTests(unittest.TestCase):
    def test_candidate_selects_reference_title_in_sql_model(self) -> None:
        profile = json.loads(MANIFEST.read_text(encoding="utf-8"))["sql_selection"]
        reference = PurePosixPath(profile["reference_folder"]).name
        candidate = PurePosixPath(profile["candidate_folder"]).name
        self.assertEqual(profile["reference_path"], profile["reference_folder"] + "/reference-track.wav")
        self.assertEqual(profile["candidate_path"], profile["candidate_folder"] + "/candidate-track.wav")
        self.assertLessEqual(len(candidate.encode("utf-8")), 255)
        self.assertFalse(any(char in candidate for char in "/\x00%_\\"))

        db = sqlite3.connect(":memory:")
        db.create_collation("cldr", lambda left, right: (left > right) - (left < right))
        db.executescript(
            "CREATE TABLE folders(folderid INTEGER, foldername TEXT, basepath TEXT);"
            "CREATE TABLE files(fid INTEGER, folderid INTEGER, ftype INTEGER, "
            "playable INTEGER, filename TEXT);"
        )
        prefix = "/media/test/MMIControl/"
        folders = [
            (1, reference, prefix + reference + "/"),
            (2, candidate, prefix + candidate + "/"),
        ]
        db.executemany("INSERT INTO folders VALUES(?,?,?)", folders)
        db.executemany("INSERT INTO files VALUES(?,?,?,?,?)", [
            (10, 1, 1, 1, "reference-track.wav"),
            (20, 2, 1, 1, "candidate-track.wav"),
        ])

        # This is the selection format from the analyzed media binary. The
        # probe name contains no LIKE metacharacters requiring OEM escaping.
        selection = (
            'SELECT f.fid FROM folders AS fo INNER JOIN files AS f '
            'ON fo.folderid = f.folderid AND f.ftype != 5 '
            'WHERE fo.basepath LIKE  "%s" || "%%%%" ESCAPE \'%c\' '
            'ORDER BY fo.basepath COLLATE cldr, f.filename COLLATE cldr ASC;'
        )

        def selected_ids(basepath: str) -> list[int]:
            return [row[0] for row in db.execute(selection % (basepath, "\\"))]

        self.assertEqual(selected_ids(folders[0][2]), [10])
        self.assertEqual(selected_ids(folders[1][2]), [10])

        # With no matching reference folder, the injected condition selects
        # nothing. The vehicle result can still differ because indexing and
        # playback are not reproduced here.
        db.execute("UPDATE folders SET foldername=? WHERE folderid=1", ("renamed",))
        self.assertEqual(selected_ids(folders[1][2]), [])
        db.close()


if __name__ == "__main__":
    unittest.main()
