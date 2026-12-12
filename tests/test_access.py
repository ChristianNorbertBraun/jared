import contextlib
import datetime as dt
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jared import __main__ as cli
from jared import access, config
from jared.bridge import ACCESS, TOOLS, Bridge, tools

NOW = dt.datetime(2026, 12, 14, 8, 0, 0, tzinfo=dt.timezone.utc)
CLIENT_SECRET, PAPERLESS_SECRET = "CLIENT-TOKEN-SECRET" * 3, "PAPERLESS-TOKEN-SECRET" * 2
URL, LINK = "http://127.0.0.1:8793", "https://marker-host.example.ts.net:8443"   # must not leak either
CONFIG = f'[paperless]\nurl = "{URL}"\nlink = "{LINK}"\n'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.paths = config.Paths(root / "conf", root / "state")
        self.out = root / "out"
        for d in (self.paths.conf, self.out):
            d.mkdir()

    def put(self, name: str, text: str) -> Path:
        path = self.paths.conf / name
        path.write_text(text + "\n")
        return path

    def set_up_everything(self, extra: str = ""):
        self.put("paperless-token", PAPERLESS_SECRET)
        for client in ("merlin", "anton"):
            self.put(f"token-{client}", CLIENT_SECRET)
        self.paths.config.write_text(CONFIG + extra)

    def report(self):
        return access.report("jared", "9.9.9", Bridge(None, log=lambda *_: None), self.paths.token_files(),
                             access.credentials(self.paths), NOW)


class ClassTests(Base):
    def test_every_tool_has_a_class(self):
        self.assertEqual(set(ACCESS), {t["name"] for t in TOOLS})
        self.assertEqual(set(ACCESS), {t["name"] for t in tools("Another field")})   # the names are fixed
        self.assertLessEqual(set(ACCESS.values()), set(access.CLASSES))

    def test_only_the_update_writes(self):
        self.assertEqual([name for name, cls in ACCESS.items() if cls.endswith("-write")], ["jared_update_apply"])
        self.assertEqual(ACCESS["jared_update_apply"], "internal-write")
        for name in ("archiv_suchen", "archiv_dokument", "archiv_inhalt", "archiv_posteingang", "archiv_fristen"):
            with self.subTest(name=name):
                self.assertEqual(ACCESS[name], "foreign-read")   # letters and invoices are written by third parties
        self.assertEqual((ACCESS["archiv_ueberblick"], ACCESS["jared_update_check"]), ("own-read", "own-read"))


class ReportTests(Base):
    def tools(self, report, client):
        return {t["name"]: (t["group"], t["class"]) for c in report["clients"] if c["name"] == client for t in c["tools"]}

    def test_every_client_gets_every_tool_with_its_class(self):
        self.set_up_everything()
        report = self.report()
        self.assertEqual(set(report), {"schema", "service", "version", "written", "clients", "credentials"})
        self.assertEqual((report["schema"], report["service"], report["version"], report["written"]),
                         (1, "jared", "9.9.9", "2026-12-14T08:00:00Z"))
        self.assertEqual([c["name"] for c in report["clients"]], ["anton", "merlin"])
        for client in report["clients"]:
            self.assertEqual(set(client), {"name", "token_changed", "tools"})
            self.assertRegex(client["token_changed"], r"^\d{4}-\d\d-\d\d$")
        merlin = self.tools(report, "merlin")
        self.assertEqual(merlin, self.tools(report, "anton"))
        self.assertEqual(sorted(merlin), sorted(ACCESS))
        self.assertEqual(merlin["archiv_inhalt"], ("archiv", "foreign-read"))
        self.assertEqual(merlin["archiv_ueberblick"], ("archiv", "own-read"))
        self.assertEqual(merlin["jared_update_check"], ("jared", "own-read"))
        self.assertEqual(merlin["jared_update_apply"], ("jared", "internal-write"))

    def test_the_credential_is_named_but_never_shown(self):
        self.set_up_everything()
        os.utime(self.paths.paperless_token, (0, dt.datetime(2026, 10, 11, 12, tzinfo=dt.timezone.utc).timestamp()))
        report = self.report()
        self.assertEqual(report["credentials"], [{"name": "paperless", "kind": "api-token", "present": True,
                                                  "changed": "2026-10-11", "scopes": []}])

    def test_the_report_holds_no_secret_no_path_and_no_address(self):
        self.set_up_everything(f'[access]\ndir = "{self.out}"\n')
        self.assertEqual(config.load_paperless(self.paths.config).link, LINK)   # the markers are really in the config
        with contextlib.redirect_stderr(io.StringIO()):
            cli._publish_access(self.paths, Bridge(None, log=lambda *_: None))
        printed = io.StringIO()
        with mock.patch.object(config.Paths, "default", return_value=self.paths), contextlib.redirect_stdout(printed):
            self.assertEqual(cli.cmd_access(mock.Mock()), 0)
        self.assertEqual(json.loads(printed.getvalue())["clients"], json.loads((self.out / "jared.json").read_text())["clients"])
        for text in (json.dumps(self.report()), (self.out / "jared.json").read_text(), printed.getvalue()):
            self.assertIn("archiv_suchen", text)
            for marker in (CLIENT_SECRET, "CLIENT-TOKEN-SECRET", PAPERLESS_SECRET, "PAPERLESS-TOKEN-SECRET", URL, "8793",
                           LINK, "marker-host", self.tmp.name, str(self.paths.conf), str(self.out), "token-merlin",
                           "paperless-token", "/"):
                with self.subTest(marker=marker):
                    self.assertNotIn(marker, text)

    def test_a_missing_credential_is_reported_as_missing(self):
        self.put("token-merlin", CLIENT_SECRET)
        report = self.report()
        self.assertEqual(report["credentials"], [{"name": "paperless", "kind": "api-token", "present": False,
                                                  "changed": None, "scopes": []}])
        self.assertRegex(report["clients"][0]["token_changed"], r"^\d{4}-\d\d-\d\d$")

    def test_a_token_file_with_a_bad_client_name_is_refused(self):
        self.put("token-merlin", CLIENT_SECRET)
        self.assertEqual(self.paths.token_files(), {"merlin": self.paths.conf / "token-merlin"})
        self.put("token-Bad", CLIENT_SECRET)
        with self.assertRaises(config.ConfigError):
            self.paths.token_files()


class WriteTests(Base):
    def test_the_file_is_replaced_in_one_step_and_readable_by_everyone(self):
        (self.out / "jared.json").write_text("old")
        target = access.write({"schema": 1, "service": "jared", "note": "Grüße"}, self.out, "jared")
        self.assertEqual(json.loads(target.read_text()), {"schema": 1, "service": "jared", "note": "Grüße"})
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual([p.name for p in self.out.iterdir()], ["jared.json"])   # no temporary file is left

    def test_a_failure_leaves_no_temporary_file(self):
        with self.assertRaises(TypeError):
            access.write({"bad": object()}, self.out, "jared")
        self.assertEqual(list(self.out.iterdir()), [])


class ConfigTests(Base):
    def load(self, text):
        self.paths.config.write_text(text)
        return config.load_access(self.paths.config)

    def test_the_section_is_optional_and_checked(self):
        self.assertIsNone(self.load(""))
        self.assertEqual(self.load('[access]\ndir = "/srv/agent-access"'), config.AccessConfig(Path("/srv/agent-access"), "jared"))
        self.assertEqual(self.load('[access]\ndir = "/x"\nname = "jared-2"').name, "jared-2")
        for bad in ('access = 1', '[access]', '[access]\ndir = "relative"', '[access]\ndir = 3',
                    '[access]\ndir = "/x"\nname = "../etc"', '[access]\ndir = "/x"\nname = "A"'):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                self.load(bad)

    def test_config_check_loads_the_section_and_says_on_or_off(self):
        self.put("token-merlin", CLIENT_SECRET)
        with mock.patch.object(config.Paths, "default", return_value=self.paths):
            for text, said in (("", "access report off)"), (f'[access]\ndir = "{self.out}"', "access report on)")):
                self.paths.config.write_text(text)
                out = io.StringIO()
                with self.subTest(text=text), contextlib.redirect_stdout(out):
                    self.assertEqual(cli.cmd_config_check(mock.Mock(strict=False)), 0)
                self.assertIn(said, out.getvalue())
            self.paths.config.write_text('[access]\ndir = "relative"')
            with self.assertRaises(config.ConfigError):
                cli.cmd_config_check(mock.Mock(strict=False))
        self.assertEqual(list(self.out.iterdir()), [])   # the check never writes the report


class PublishTests(Base):
    def publish(self, text):
        self.set_up_everything(text)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cli._publish_access(self.paths, Bridge(None, log=lambda *_: None))
        return err.getvalue()

    def test_the_report_is_written_when_the_section_is_there(self):
        self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"'), "")
        report = json.loads((self.out / "jared.json").read_text())
        self.assertEqual((report["service"], report["version"], [c["name"] for c in report["clients"]]),
                         ("jared", cli.__version__, ["anton", "merlin"]))
        self.assertEqual([c["name"] for c in report["credentials"]], ["paperless"])

    def test_the_name_sets_the_file(self):
        self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"\nname = "jared-2"'), "")
        self.assertEqual([p.name for p in self.out.iterdir()], ["jared-2.json"])

    def test_nothing_is_written_without_the_section(self):
        self.assertEqual(self.publish(""), "")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_a_directory_that_cannot_be_written_is_said_and_does_not_stop_the_service(self):
        message = self.publish(f'[access]\ndir = "{self.out}/missing"')
        self.assertEqual(message, "access report not written: FileNotFoundError\n")
        self.assertNotIn(str(self.out), message)

    def test_no_failure_stops_the_service(self):
        self.assertEqual(self.publish('[access]\ndir = "relative"'), "access report not written: ConfigError\n")
        with mock.patch.object(Bridge, "access", side_effect=KeyError("a tool without a class")):
            self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"'), "access report not written: KeyError\n")
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
