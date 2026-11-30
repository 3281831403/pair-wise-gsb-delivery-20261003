# test_mailmap.py -- Tests for dulwich.mailmap
# Copyright (C) 2018 Jelmer Vernooij <jelmer@jelmer.uk>
#
# SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-or-later
# Dulwich is dual-licensed under the Apache License, Version 2.0 and the GNU
# General Public License as published by the Free Software Foundation; version 2.0
# or (at your option) any later version. You can redistribute it and/or
# modify it under the terms of either of these two licenses.
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# You should have received a copy of the licenses; if not, see
# <http://www.gnu.org/licenses/> for a copy of the GNU General Public License
# and <http://www.apache.org/licenses/LICENSE-2.0> for a copy of the Apache
# License, Version 2.0.
#

"""Tests for dulwich.mailmap."""

import os
import tempfile
from io import BytesIO
from unittest import TestCase

from dulwich.mailmap import (
    Mailmap,
    MailmapConflict,
    MailmapConflictError,
    MailmapError,
    read_mailmap,
)


def _case_insensitive_scenario(**options: object) -> Mailmap:
    """Build the ops@host / NightShift scenario used by the compat tests."""
    return Mailmap(
        read_mailmap(
            BytesIO(
                b"Ops <canonical@host> <ops@host>\n"
                b"NightShift <night@host> Night <ops@host>\n"
            )
        ),
        **options,
    )


class ReadMailmapTests(TestCase):
    def test_read(self) -> None:
        b = BytesIO(
            b"""\
Jane Doe         <jane@desktop.(none)>
Joe R. Developer <joe@example.com>
# A comment
<cto@company.xx>                       <cto@coompany.xx> # Comment
Some Dude <some@dude.xx>         nick1 <bugs@company.xx>
Other Author <other@author.xx>   nick2 <bugs@company.xx>
Other Author <other@author.xx>         <nick2@company.xx>
Santa Claus <santa.claus@northpole.xx> <me@company.xx>
"""
        )
        self.assertEqual(
            [
                ((b"Jane Doe", b"jane@desktop.(none)"), None),
                ((b"Joe R. Developer", b"joe@example.com"), None),
                ((None, b"cto@company.xx"), (None, b"cto@coompany.xx")),
                (
                    (b"Some Dude", b"some@dude.xx"),
                    (b"nick1", b"bugs@company.xx"),
                ),
                (
                    (b"Other Author", b"other@author.xx"),
                    (b"nick2", b"bugs@company.xx"),
                ),
                (
                    (b"Other Author", b"other@author.xx"),
                    (None, b"nick2@company.xx"),
                ),
                (
                    (b"Santa Claus", b"santa.claus@northpole.xx"),
                    (None, b"me@company.xx"),
                ),
            ],
            list(read_mailmap(b)),
        )


class MailmapTests(TestCase):
    def test_lookup(self) -> None:
        m = Mailmap()
        m.add_entry((b"Jane Doe", b"jane@desktop.(none)"), (None, None))
        m.add_entry((b"Joe R. Developer", b"joe@example.com"), None)
        m.add_entry((None, b"cto@company.xx"), (None, b"cto@coompany.xx"))
        m.add_entry((b"Some Dude", b"some@dude.xx"), (b"nick1", b"bugs@company.xx"))
        m.add_entry(
            (b"Other Author", b"other@author.xx"),
            (b"nick2", b"bugs@company.xx"),
        )
        m.add_entry((b"Other Author", b"other@author.xx"), (None, b"nick2@company.xx"))
        m.add_entry(
            (b"Santa Claus", b"santa.claus@northpole.xx"),
            (None, b"me@company.xx"),
        )
        self.assertEqual(
            b"Jane Doe <jane@desktop.(none)>",
            m.lookup(b"Jane Doe <jane@desktop.(none)>"),
        )
        self.assertEqual(
            b"Jane Doe <jane@desktop.(none)>",
            m.lookup(b"Jane Doe <jane@example.com>"),
        )
        self.assertEqual(
            b"Jane Doe <jane@desktop.(none)>",
            m.lookup(b"Jane D. <jane@desktop.(none)>"),
        )
        self.assertEqual(
            b"Some Dude <some@dude.xx>", m.lookup(b"nick1 <bugs@company.xx>")
        )
        self.assertEqual(b"CTO <cto@company.xx>", m.lookup(b"CTO <cto@coompany.xx>"))

    def test_lookup_with_identity_tuple(self) -> None:
        """Test lookup using an identity tuple instead of a string."""
        m = Mailmap()
        m.add_entry(
            (b"Real Name", b"real@example.com"), (b"Alias", b"alias@example.com")
        )

        # Test lookup with a tuple
        self.assertEqual(
            (b"Real Name", b"real@example.com"),
            m.lookup((b"Alias", b"alias@example.com")),
        )

        # Test lookup with another tuple that doesn't match anything
        self.assertEqual(
            (b"Unknown", b"unknown@example.com"),
            m.lookup((b"Unknown", b"unknown@example.com")),
        )

    def test_lookup_with_no_match(self) -> None:
        """Test lookup when no match is found."""
        m = Mailmap()
        m.add_entry(
            (b"Real Name", b"real@example.com"), (b"Alias", b"alias@example.com")
        )

        # No match should return the original identity
        original = b"Unknown <unknown@example.com>"
        self.assertEqual(original, m.lookup(original))

    def test_lookup_partial_matches(self) -> None:
        """Test lookup with partial matches (name or email only)."""
        m = Mailmap()
        # Add entry with only name
        m.add_entry((b"Real Name", None), (b"Any Name", None))
        # Add entry with only email
        m.add_entry((None, b"real@example.com"), (None, b"other@example.com"))

        # Match by name
        self.assertEqual(
            b"Real Name <any@example.com>", m.lookup(b"Any Name <any@example.com>")
        )

        # Match by email
        self.assertEqual(
            b"Any Name <real@example.com>", m.lookup(b"Any Name <other@example.com>")
        )

    def test_add_entry_name_or_email_only(self) -> None:
        """Test adding entries with only name or only email."""
        m = Mailmap()

        # Entry with only canonical name
        m.add_entry((b"Real Name", None), (b"Alias", b"alias@example.com"))

        # Entry with only canonical email
        m.add_entry((None, b"real@example.com"), (b"Other", b"other@example.com"))

        # Lookup should properly combine the identity parts
        self.assertEqual(
            b"Real Name <alias@example.com>", m.lookup(b"Alias <alias@example.com>")
        )

        self.assertEqual(
            b"Other <real@example.com>", m.lookup(b"Other <other@example.com>")
        )

    def test_init_with_iterator(self) -> None:
        """Test initializing Mailmap with an iterator of entries."""
        entries = [
            ((b"Real Name", b"real@example.com"), (b"Alias", b"alias@example.com")),
            ((b"Another", b"another@example.com"), None),
        ]

        m = Mailmap(iter(entries))

        # Verify the entries were added
        self.assertEqual(
            b"Real Name <real@example.com>", m.lookup(b"Alias <alias@example.com>")
        )
        self.assertEqual(
            b"Another <another@example.com>",
            m.lookup(b"Another <another@example.com>"),
        )

    def test_lookup_with_none_name(self) -> None:
        """Test lookup when canonical name is None (only email is canonical)."""
        m = Mailmap()
        # Add entry with canonical email but no canonical name
        m.add_entry((None, b"real@example.com"), (b"Alias", b"alias@example.com"))

        # When canonical name is None, use original name
        result = m.lookup(b"Alias <alias@example.com>")
        self.assertEqual(b"Alias <real@example.com>", result)

        # Test formatting when name becomes empty
        m2 = Mailmap()
        m2.add_entry((None, b"real@example.com"), (None, b"alias@example.com"))
        result2 = m2.lookup(b" <alias@example.com>")
        # When both names are None/empty, result has empty name
        self.assertEqual(b" <real@example.com>", result2)

    def test_lookup_with_none_email(self) -> None:
        """Test lookup when canonical email is None (only name is canonical)."""
        m = Mailmap()
        # Add entry with canonical name but no canonical email
        m.add_entry((b"Real Name", None), (b"Alias", b"alias@example.com"))

        # When canonical email is None, use original email
        result = m.lookup(b"Alias <alias@example.com>")
        self.assertEqual(b"Real Name <alias@example.com>", result)

        # Test formatting when email becomes empty
        m2 = Mailmap()
        m2.add_entry((b"Real Name", None), (b"Alias", None))
        result2 = m2.lookup(b"Alias <>")
        # When both emails are None/empty, result has empty email
        self.assertEqual(b"Real Name <>", result2)

    def test_from_path(self) -> None:
        """Test creating Mailmap from a file path."""
        # Create a temporary mailmap file
        with tempfile.NamedTemporaryFile(
            mode="wb", delete=False, suffix=".mailmap"
        ) as f:
            f.write(b"Real Name <real@example.com> <alias@example.com>\n")
            f.write(b"Another Person <another@example.com>\n")
            mailmap_path = f.name

        try:
            # Load from path
            m = Mailmap.from_path(mailmap_path)

            # Verify entries were loaded
            self.assertEqual(
                b"Real Name <real@example.com>", m.lookup(b"Alias <alias@example.com>")
            )
        finally:
            os.unlink(mailmap_path)


class MailmapCaseInsensitiveTests(TestCase):
    """Tests for the optional case-insensitive email matching mode."""

    def test_exact_mode_is_default_and_unchanged(self) -> None:
        """Without the flag the historical exact behaviour is preserved."""
        m = _case_insensitive_scenario()
        self.assertFalse(m.case_insensitive)
        self.assertFalse(m.ignore_email_case)
        self.assertEqual(b"Night <OPS@HOST>", m.lookup(b"Night <OPS@HOST>"))
        self.assertEqual(b"Day <OPS@HOST>", m.lookup(b"Day <OPS@HOST>"))

    def test_compat_mode_combines_rules_case_insensitively(self) -> None:
        """Combined rules still win over the generic rule after folding."""
        m = _case_insensitive_scenario(case_insensitive=True)
        self.assertEqual(
            b"NightShift <night@host>", m.lookup(b"Night <OPS@HOST>")
        )
        self.assertEqual(b"Ops <canonical@host>", m.lookup(b"Day <OPS@HOST>"))

    def test_names_remain_case_sensitive_in_compat_mode(self) -> None:
        """Folding only applies to the email, never to the name."""
        m = _case_insensitive_scenario(case_insensitive=True)
        # "night" is not the configured "Night", so the combined rule misses
        # and only the generic email rule applies.
        self.assertEqual(b"Ops <canonical@host>", m.lookup(b"night <OPS@HOST>"))
        # The exact name still selects the combined NightShift rule.
        self.assertEqual(
            b"NightShift <night@host>", m.lookup(b"Night <OPS@HOST>")
        )

    def test_generic_rule_falls_back_to_canonical_name(self) -> None:
        """A generic email rule returns the configured canonical name."""
        m = _case_insensitive_scenario(case_insensitive=True)
        self.assertEqual(b"Ops <canonical@host>", m.lookup(b"Day <OPS@HOST>"))

    def test_canonical_bytes_are_preserved(self) -> None:
        """Canonical names and emails are output as configured."""
        m = _case_insensitive_scenario(case_insensitive=True)
        result = m.lookup(b"Day <OPS@HOST>")
        self.assertIsInstance(result, bytes)
        self.assertTrue(result.startswith(b"Ops <canonical@host>"))

    def test_accepts_mode_spellings(self) -> None:
        """The compatibility mode can be enabled using several spellings."""
        for options in (
            {"mode": "compat"},
            {"ignore_case": True},
            {"ignore_email_case": True},
            {"casefold_emails": True},
            {"ignorecase": True},
        ):
            with self.subTest(options=options):
                m = _case_insensitive_scenario(**options)
                self.assertTrue(m.case_insensitive)
                self.assertEqual(
                    b"NightShift <night@host>", m.lookup(b"Night <OPS@HOST>")
                )
                self.assertEqual(
                    b"Ops <canonical@host>", m.lookup(b"Day <OPS@HOST>")
                )

    def test_per_lookup_override(self) -> None:
        """A single lookup can enable or disable the compatibility mode."""
        m = _case_insensitive_scenario()
        self.assertEqual(
            b"NightShift <night@host>",
            m.lookup(b"Night <OPS@HOST>", case_insensitive=True),
        )
        compat = _case_insensitive_scenario(case_insensitive=True)
        self.assertEqual(
            b"Night <OPS@HOST>",
            compat.lookup(b"Night <OPS@HOST>", case_insensitive=False),
        )

    def test_exact_instance_unaffected_in_same_process(self) -> None:
        """An exact-mode instance keeps exact results alongside a compat one."""
        exact = _case_insensitive_scenario()
        compat = _case_insensitive_scenario(case_insensitive=True)
        self.assertEqual(b"Night <OPS@HOST>", exact.lookup(b"Night <OPS@HOST>"))
        self.assertEqual(
            b"NightShift <night@host>", compat.lookup(b"Night <OPS@HOST>")
        )
        # Re-check the exact instance after the compat lookups ran.
        self.assertEqual(b"Day <OPS@HOST>", exact.lookup(b"Day <OPS@HOST>"))

    def test_tuple_lookup_returns_tuple(self) -> None:
        """Tuple inputs keep their shape and get canonical spelling."""
        m = _case_insensitive_scenario(case_insensitive=True)
        self.assertEqual(
            (b"NightShift", b"night@host"),
            m.lookup((b"Night", b"OPS@HOST")),
        )
        self.assertEqual(
            (b"Ops", b"canonical@host"),
            m.lookup((b"Day", b"OPS@HOST")),
        )

    def test_bytes_lookup_returns_bytes(self) -> None:
        """Bytes inputs keep their shape and get canonical spelling."""
        m = _case_insensitive_scenario(case_insensitive=True)
        self.assertEqual(
            b"NightShift <night@host>", m.lookup(b"Night <OPS@HOST>")
        )
        self.assertIsInstance(m.lookup(b"Day <OPS@HOST>"), bytes)

    def test_partial_canonical_fields_fall_back(self) -> None:
        """Fields absent from the canonical identity are taken from input."""
        m = Mailmap(case_insensitive=True)
        m.add_entry((None, b"real@example.com"), (b"Nick", b"NICK@Example.COM"))
        # Email canonicalised, name kept from the query.
        self.assertEqual(
            b"Nick <real@example.com>", m.lookup(b"Nick <nick@example.com>")
        )
        m2 = Mailmap(case_insensitive=True)
        m2.add_entry((b"Real Name", None), (b"Nick", b"NICK@Example.COM"))
        # Name canonicalised, email kept from the query.
        self.assertEqual(
            b"Real Name <NICK@Example.COM>", m2.lookup(b"Nick <NICK@Example.COM>")
        )
        self.assertEqual(
            b"Real Name <nick@example.com>", m2.lookup(b"Nick <nick@example.com>")
        )

    def test_conflict_type_hierarchy(self) -> None:
        """The conflict is a discoverable MailmapError/ValueError."""
        self.assertTrue(issubclass(MailmapConflict, MailmapError))
        self.assertTrue(issubclass(MailmapError, ValueError))
        self.assertIs(MailmapConflict, MailmapConflictError)

    def test_equivalent_records_at_same_priority_accepted(self) -> None:
        """Case-only variants of the same canonical person are not rejected."""
        m = Mailmap(case_insensitive=True)
        m.add_entry((b"Ops", b"canonical@host"), (None, b"ops@host"))
        m.add_entry((b"Ops", b"canonical@host"), (None, b"OPS@HOST"))
        self.assertEqual(b"Ops <canonical@host>", m.lookup(b"Z <oPs@HoSt>"))

    def test_file_conflict_is_rejected_with_location(self) -> None:
        """Two same-priority records folding to different people are rejected."""
        with tempfile.NamedTemporaryFile(
            mode="wb", delete=False, suffix=".mailmap"
        ) as f:
            f.write(b"Ops <canonical@host> <ops@host>\n")
            f.write(b"Day <day@host> <OPS@HOST>\n")
            path = f.name
        try:
            with self.assertRaises(MailmapConflict) as ctx:
                Mailmap.from_path(path, case_insensitive=True)
            self.assertEqual(path, ctx.exception.path)
            self.assertEqual(2, ctx.exception.line)
            self.assertIn("line 2", str(ctx.exception))
            self.assertIn(path, str(ctx.exception))
        finally:
            os.unlink(path)

    def test_file_equivalent_records_accepted(self) -> None:
        """Identical-target records that fold together load fine."""
        with tempfile.NamedTemporaryFile(
            mode="wb", delete=False, suffix=".mailmap"
        ) as f:
            f.write(b"Ops <canonical@host> <ops@host>\n")
            f.write(b"Ops <canonical@host> <OPS@HOST>\n")
            path = f.name
        try:
            m = Mailmap.from_path(path, case_insensitive=True)
            self.assertEqual(b"Ops <canonical@host>", m.lookup(b"X <OPS@HOST>"))
        finally:
            os.unlink(path)

    def test_conflict_reported_on_lookup_after_tolerant_load(self) -> None:
        """A non-compat load stays inspectable; compat lookup locates it."""
        with tempfile.NamedTemporaryFile(
            mode="wb", delete=False, suffix=".mailmap"
        ) as f:
            f.write(b"Ops <canonical@host> <ops@host>\n")
            f.write(b"Day <day@host> <OPS@HOST>\n")
            path = f.name
        try:
            m = Mailmap.from_path(path)
            # Exact mode is unaffected and deterministic.
            self.assertEqual(b"Day <day@host>", m.lookup(b"Day <OPS@HOST>"))
            with self.assertRaises(MailmapConflict) as ctx:
                m.lookup(b"Day <OPS@HOST>", case_insensitive=True)
            self.assertEqual(path, ctx.exception.path)
            self.assertEqual(2, ctx.exception.line)
        finally:
            os.unlink(path)

    def test_add_entry_accepts_compat_mode_keyword(self) -> None:
        """add_entry follows the same rule as loading from a file."""
        m = _case_insensitive_scenario()
        m.add_entry(
            (b"Ops", b"canonical@host"),
            (None, b"OPS@HOST"),
            case_insensitive=True,
        )
        self.assertEqual(b"Ops <canonical@host>", m.lookup(b"X <ops@host>"))
        with self.assertRaises(MailmapConflict) as ctx:
            m.add_entry(
                (b"Day", b"day@host"),
                (None, b"oPs@HoSt"),
                case_insensitive=True,
            )
        self.assertEqual(b"ops@host", ctx.exception.email)

    def test_conflict_is_atomic(self) -> None:
        """A rejected entry leaves name, email and combined lookups intact."""
        m = _case_insensitive_scenario(case_insensitive=True)
        before = (
            m.lookup(b"Ops <anything@host>"),  # name-only
            m.lookup(b"Anyone <ops@host>"),  # email-only
            m.lookup(b"Night <ops@host>"),  # combined
        )
        with self.assertRaises(MailmapConflict):
            # A generic entry registers a name-only and an email-only key;
            # its email key collides with the generic ops@host rule.
            m.add_entry((b"Day", b"OPS@HOST"), None)
        after = (
            m.lookup(b"Ops <anything@host>"),
            m.lookup(b"Anyone <ops@host>"),
            m.lookup(b"Night <ops@host>"),
        )
        self.assertEqual(before, after)
        # The name-only half of the rejected entry must not have leaked.
        self.assertEqual(b"Day <other@host>", m.lookup(b"Day <other@host>"))
