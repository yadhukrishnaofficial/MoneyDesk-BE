"""Multiple accounts, split payments, transfers, corrections and lending with money movements."""

from accounts.models import User

from .test_api import API, ApiTestCase, rupees

CANARA_AND_CASH = [
    {"name": "Canara", "kind": "bank", "balance": rupees(8000), "isSalaryAccount": True},
    {"name": "Cash in hand", "kind": "cash", "balance": rupees(500)},
]


class AccountsTestCase(ApiTestCase):
    def setUp(self):
        super().setUp()
        # Set up on 1 Dec (payday): the 35,000 salary lands in Canara on top of the balances given.
        self.assertEqual(self.setup_salary(accounts=CANARA_AND_CASH).status_code, 201)
        ids = {a["name"]: a["id"] for a in self.accounts()["results"]}
        self.canara, self.cash = ids["Canara"], ids["Cash in hand"]

    def accounts(self, **params):
        r = self.client.get(f"{API}/accounts/", params)
        self.assertEqual(r.status_code, 200, r.json())
        return r.json()

    def balance(self, account_id):
        return next(a["balance"] for a in self.accounts(archived="true")["results"] if a["id"] == account_id)

    def assert_totals_match(self):
        """The sum over accounts is always the actual balance the budget uses."""
        self.assertEqual(self.accounts()["total"], self.budget()["actualBalance"])

    def expense(self, amount, payments, **extra):
        return self.client.post(
            f"{API}/transactions/",
            {
                "type": "expense",
                "amount": amount,
                "categoryId": "transport",
                "description": "Fuel",
                "date": "2026-12-10",
                "payments": payments,
                **extra,
            },
            format="json",
        )


class AccountBalanceTests(AccountsTestCase):
    def test_setup_with_several_accounts(self):
        body = self.accounts()
        names = [(a["name"], a["balance"], a["isSalaryAccount"]) for a in body["results"]]
        self.assertEqual(
            names, [("Canara", rupees(8000 + 35000), True), ("Cash in hand", rupees(500), False)]
        )
        self.assertEqual(body["total"], rupees(43500))
        self.assert_totals_match()

    def test_split_payment(self):
        r = self.expense(rupees(1000), [{"accountId": self.cash, "amount": rupees(500)}, {"accountId": self.canara, "amount": rupees(500)}])
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(sorted(leg["amount"] for leg in r.json()["legs"]), [-rupees(500), -rupees(500)])
        self.assertEqual(self.balance(self.cash), 0)
        self.assertEqual(self.balance(self.canara), rupees(42500))
        self.assertEqual(self.budget()["discretionarySpent"], rupees(1000))
        self.assert_totals_match()

    def test_split_must_add_up_and_use_own_accounts(self):
        r = self.expense(rupees(1000), [{"accountId": self.cash, "amount": rupees(400)}])
        self.assertEqual(r.status_code, 400)
        self.assertIn("payments", r.json())
        r = self.expense(rupees(100), [{"accountId": self.cash, "amount": rupees(50)}, {"accountId": self.cash, "amount": rupees(50)}])
        self.assertEqual(r.status_code, 400)

        other = User.objects.create_user(email="other@example.com", password="a-strong-pass-123")
        self.client.force_authenticate(other)
        self.setup_salary()
        theirs = self.accounts()["results"][0]["id"]
        self.client.force_authenticate(self.user)
        r = self.expense(rupees(100), [{"accountId": theirs, "amount": rupees(100)}])
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.budget()["discretionarySpent"], 0)  # nothing half-saved

    def test_transfer_moves_money_without_spending(self):
        before = self.budget()
        r = self.client.post(
            f"{API}/transfers/",
            {"fromAccountId": self.canara, "toAccountId": self.cash, "amount": rupees(2000), "date": "2026-12-10"},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(r.json()["type"], "transfer")
        self.assertEqual(self.balance(self.cash), rupees(2500))
        self.assertEqual(self.balance(self.canara), rupees(41000))
        after = self.budget()
        self.assertEqual(
            (after["actualBalance"], after["income"], after["discretionarySpent"]),
            (before["actualBalance"], before["income"], before["discretionarySpent"]),
        )
        same = self.client.post(
            f"{API}/transfers/",
            {"fromAccountId": self.cash, "toAccountId": self.cash, "amount": 100, "date": "2026-12-10"},
            format="json",
        )
        self.assertEqual(same.status_code, 400)

    def test_bill_paid_from_chosen_account(self):
        rent = self.add_commitment("Rent", rupees(300), "2026-12-05", kind="rent")
        r = self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid", "accountId": self.cash}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(self.balance(self.cash), rupees(200))
        self.assert_totals_match()

    def test_balance_correction_on_one_account(self):
        r = self.client.put(f"{API}/accounts/{self.cash}/balance/", {"balance": rupees(350)}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(r.json()["balance"], rupees(350))
        budget = self.budget()
        self.assertEqual(budget["actualBalance"], rupees(43350))
        self.assertEqual(budget["discretionarySpent"], 0)  # a correction isn't spending
        report = self.client.get(f"{API}/reports/overview/").json()["totals"]
        self.assertEqual(report["expenses"], 0)
        self.assert_totals_match()

    def test_account_added_later(self):
        r = self.client.post(f"{API}/accounts/", {"name": "SBI", "kind": "bank", "balance": rupees(1200)}, format="json")
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(r.json()["balance"], rupees(1200))
        self.assertEqual(self.budget()["actualBalance"], rupees(44700))
        dup = self.client.post(f"{API}/accounts/", {"name": "sbi", "balance": 0}, format="json")
        self.assertEqual(dup.status_code, 400)
        self.assert_totals_match()

    def test_archive_rules(self):
        r = self.client.patch(f"{API}/accounts/{self.cash}/", {"isArchived": True}, format="json")
        self.assertEqual(r.status_code, 400)  # still holds money
        r = self.client.patch(f"{API}/accounts/{self.canara}/", {"isArchived": True}, format="json")
        self.assertEqual(r.status_code, 400)  # salary account

        self.client.put(f"{API}/accounts/{self.cash}/balance/", {"balance": 0}, format="json")
        r = self.client.patch(f"{API}/accounts/{self.cash}/", {"isArchived": True, "name": "Old cash"}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual([a["name"] for a in self.accounts()["results"]], ["Canara"])

    def test_change_salary_account(self):
        r = self.edit_salary(salaryAccountId=self.cash)
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(r.json()["salaryAccountId"], self.cash)
        # This cycle's salary moves with it.
        self.assertEqual(self.balance(self.cash), rupees(35500))
        self.assertEqual(self.balance(self.canara), rupees(8000))
        self.assert_totals_match()


class LendingTestCase(AccountsTestCase):
    def lend(self, amount, account=None, direction="lent", person="Ravi", day="2026-12-05"):
        body = {"direction": direction, "person": person, "amount": amount, "date": day}
        if account:
            body["accountId"] = account
        r = self.client.post(f"{API}/lending/", body, format="json")
        self.assertEqual(r.status_code, 201, r.json())
        return r.json()

    def repay(self, record, amount, account=None, day="2026-12-10"):
        body = {"amount": amount, "date": day, **({"accountId": account} if account else {})}
        return self.client.post(f"{API}/lending/{record}/repayments/", body, format="json")


class LendingMoneyTests(LendingTestCase):
    def test_lending_moves_money_but_is_not_spending(self):
        record = self.lend(rupees(2000), self.canara)
        self.assertEqual((record["accountName"], record["remaining"]), ("Canara", rupees(2000)))
        self.assertEqual(self.balance(self.canara), rupees(41000))
        budget = self.budget()
        self.assertEqual(budget["actualBalance"], rupees(41500))
        self.assertEqual(budget["discretionarySpent"], 0)
        self.assertEqual(budget["otherMovements"], -rupees(2000))
        self.assert_totals_match()

    def test_partial_then_full_repayment(self):
        record = self.lend(rupees(2000), self.canara)["id"]
        r = self.repay(record, rupees(500), self.cash)
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual((r.json()["repaid"], r.json()["remaining"], r.json()["isSettled"]), (rupees(500), rupees(1500), False))
        self.assertEqual(self.balance(self.cash), rupees(1000))

        self.assertEqual(self.repay(record, rupees(2000), self.cash).status_code, 400)  # more than owed
        r = self.repay(record, rupees(1500), self.canara)
        self.assertTrue(r.json()["isSettled"])
        self.assertEqual(self.balance(self.canara), rupees(42500))  # 1,500 back here, 500 went to cash
        totals = self.client.get(f"{API}/lending/").json()["totals"]
        self.assertEqual(totals["owedToMe"], 0)
        self.assert_totals_match()

    def test_borrowing_puts_money_in(self):
        record = self.lend(rupees(1000), self.cash, direction="borrowed", person="Anu")
        self.assertEqual(self.balance(self.cash), rupees(1500))
        self.repay(record["id"], rupees(1000), self.cash)
        self.assertEqual(self.balance(self.cash), rupees(500))
        self.assert_totals_match()

    def test_note_only_record_moves_nothing(self):
        before = self.budget()["actualBalance"]
        record = self.lend(rupees(700))
        self.assertIsNone(record["accountId"])
        self.repay(record["id"], rupees(700))
        self.assertEqual(self.budget()["actualBalance"], before)

    def test_delete_undoes_money_movements(self):
        record = self.lend(rupees(2000), self.canara)["id"]
        self.repay(record, rupees(500), self.cash)
        self.assertEqual(self.client.delete(f"{API}/lending/{record}/").status_code, 204)
        self.assertEqual(self.balance(self.canara), rupees(43000))
        self.assertEqual(self.balance(self.cash), rupees(500))

    def test_edit_amount_updates_money_moved(self):
        record = self.lend(rupees(2000), self.canara)["id"]
        r = self.client.patch(f"{API}/lending/{record}/", {"amount": rupees(2500)}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(self.balance(self.canara), rupees(40500))
        self.repay(record, rupees(1000), self.cash)
        r = self.client.patch(f"{API}/lending/{record}/", {"amount": rupees(900)}, format="json")
        self.assertEqual(r.status_code, 400)  # less than already repaid


class LendingReminderTests(LendingTestCase):
    def reminders(self):
        return self.client.get(f"{API}/dashboard/summary/").json()["lendingReminders"]

    def test_reminder_only_when_money_runs_low(self):
        self.client.patch(f"{API}/me/preferences/", {"features": {"lending": True}}, format="json")
        self.lend(rupees(3000), self.canara, person="Ravi", day="2026-12-02")
        self.assertEqual(self.reminders(), [])  # plenty left

        # Spend most of it: available drops below the default ₹2,000.
        self.expense(rupees(39000), [{"accountId": self.canara, "amount": rupees(39000)}])
        reminders = self.reminders()
        self.assertEqual(
            [(r["person"], r["remaining"], r["daysAgo"]) for r in reminders], [("Ravi", rupees(3000), 8)]
        )

        self.client.patch(f"{API}/me/preferences/", {"lendingReminderBelow": 0}, format="json")
        self.assertEqual(self.reminders(), [])  # turned off

    def test_no_reminders_when_feature_off(self):
        self.lend(rupees(3000), self.canara)
        self.expense(rupees(39000), [{"accountId": self.canara, "amount": rupees(39000)}])
        self.assertEqual(self.reminders(), [])
