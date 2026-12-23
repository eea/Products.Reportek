"""search_ldap_users: the users of pas.plugins.ldap whose attributes start
with (or are) the term, one row per user."""

import unittest
from types import SimpleNamespace

from Products.Reportek.ldap_utils import USER_ATTRS, search_ldap_users


class Users(dict):
    """The users of the LDAP plugin: found by search, read by uid."""

    def __init__(self, found=None, fails=(), **users):
        super().__init__(**users)
        self.found = found or {}
        self.fails = fails
        self.searches = []

    def search(self, criteria, attrlist, exact_match):
        self.searches.append((criteria, attrlist, exact_match))
        [param] = criteria
        if param in self.fails:
            raise ValueError(param)
        return self.found.get(param, [])


def site(users):
    return SimpleNamespace(acl_users=SimpleNamespace(ldap=SimpleNamespace(users=users)))


def user_with_dn(dn):
    return SimpleNamespace(context=SimpleNamespace(DN=dn))


class SearchLdapUsersTest(unittest.TestCase):
    def test_nothing_without_a_plugin_or_a_term(self):
        self.assertEqual(search_ldap_users(SimpleNamespace(), "jo"), [])
        self.assertEqual(search_ldap_users(site(Users(found={"uid": [1]})), ""), [])

    def test_nothing_when_the_plugin_has_no_users(self):
        self.assertEqual(search_ldap_users(site(Users()), "jo"), [])
        no_users = SimpleNamespace(acl_users=SimpleNamespace(ldap=SimpleNamespace()))
        self.assertEqual(search_ldap_users(no_users, "jo"), [])

    def test_each_attribute_is_searched_for_what_starts_with_the_term(self):
        users = Users(
            found={"cn": [("jdoe", {"cn": ["John Doe"], "dn": ["uid=jdoe"]})]},
            jdoe=user_with_dn("x"),
        )
        rows = search_ldap_users(site(users), "Jo", params=("uid", "cn"))
        self.assertEqual(
            [criteria for criteria, _, _ in users.searches],
            [{"uid": "Jo*"}, {"cn": "Jo*"}],
        )
        self.assertEqual(set(users.searches[0][1]), set(USER_ATTRS))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["uid"], "jdoe")
        self.assertEqual(rows[0]["cn"], "John Doe")
        self.assertEqual(rows[0]["dn"], "uid=jdoe")
        self.assertEqual(rows[0]["mail"], "")

    def test_an_exact_match_searches_the_term_itself(self):
        users = Users(
            found={"uid": [("jdoe", {"uid": ["jdoe"], "dn": ["x"]})]},
            jdoe=user_with_dn("x"),
        )
        search_ldap_users(site(users), "jdoe", params=("uid",), exact_match=True)
        self.assertEqual(
            users.searches, [({"uid": "jdoe"}, users.searches[0][1], True)]
        )

    def test_a_user_found_twice_is_one_row(self):
        found = [("jdoe", {"uid": ["jdoe"], "dn": ["x"]})]
        users = Users(found={"uid": found, "mail": found}, jdoe=user_with_dn("x"))
        rows = search_ldap_users(site(users), "jdoe", params=("uid", "mail"))
        self.assertEqual([row["uid"] for row in rows], ["jdoe"])

    def test_an_attribute_the_directory_refuses_is_skipped(self):
        users = Users(
            found={"mail": [("jdoe", {"mail": ["j@x"], "dn": ["x"]})]},
            fails=("uid",),
            jdoe=user_with_dn("x"),
        )
        rows = search_ldap_users(site(users), "j", params=("uid", "mail"))
        self.assertEqual([row["uid"] for row in rows], ["jdoe"])

    def test_the_dn_is_read_from_the_user_when_the_search_lacks_it(self):
        users = Users(
            found={"uid": [("jdoe", {"uid": ["jdoe"]}), ("gone", {"uid": []})]},
            jdoe=user_with_dn("uid=jdoe,ou=Users"),
        )
        rows = {
            row["uid"]: row for row in search_ldap_users(site(users), "j", ("uid",))
        }
        self.assertEqual(rows["jdoe"]["dn"], "uid=jdoe,ou=Users")
        # a user that cannot be read has no dn
        self.assertEqual(rows["gone"]["dn"], "")

    def test_the_uid_attribute_names_the_row(self):
        users = Users(
            found={"cn": [("entry-1", {"uid": ["jdoe"], "dn": ["x"]})]},
            jdoe=user_with_dn("x"),
        )
        rows = search_ldap_users(site(users), "J", params=("cn",))
        self.assertEqual([row["uid"] for row in rows], ["jdoe"])
