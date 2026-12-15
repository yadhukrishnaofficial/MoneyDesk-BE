"""Editing and deleting transactions ("today" = Thu 10 Dec 2026)."""

from accounts.models import User
from finance.models import Transaction

from .test_accounts import AccountsTestCase
from .test_api import API, rupees


class EditTransactionTests(AccountsTestCase):
    def patch(self, pk, body):
        return self.client.patch(f"{API}/transactions/{pk}/", body, format="json")

    def body(self, **extra):
        return {"amount": rupees(1000), "categoryId": "transport", "description": "Fuel", "date": "2026-12-10", **extra}

    def test_edit_expense_amount_and_accounts(self):
        txn = self.expense(rupees(1000), [{"accountId": self.canara, "amount": rupees(1000)}]).json()
        canara = self.balance(self.canara)
        r = self.patch(
            txn["id"],
            self.body(
                amount=rupees(600),
                description="Petrol",
                payments=[{"accountId": self.canara, "amount": rupees(400)}, {"accountId": self.cash, "amount": rupees(200)}],
            ),
        )
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(r.json()["description"], "Petrol")
        self.assertEqual(self.balance(self.canara), canara + rupees(1000) - rupees(400))
        self.assertEqual(self.balance(self.cash), rupees(300))
        self.assert_totals_match()

    def test_edit_without_payments_keeps_the_account(self):
        txn = self.expense(rupees(100), [{"accountId": self.cash, "amount": rupees(100)}]).json()
        r = self.patch(txn["id"], self.body(amount=rupees(150)))
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(self.balance(self.cash), rupees(350))

    def test_type_cannot_change_and_bad_split_rolls_back(self):
        txn = self.expense(rupees(100), [{"accountId": self.cash, "amount": rupees(100)}]).json()
        r = self.patch(txn["id"], self.body(type="income", amount=rupees(100), payments=[{"accountId": self.cash, "amount": rupees(90)}]))
        self.assertEqual(r.status_code, 400)
        t = Transaction.objects.get(pk=txn["id"])
        self.assertEqual((t.type, t.amount), ("expense", rupees(100)))
        self.assertEqual(self.balance(self.cash), rupees(400))

    def test_edit_transfer(self):
        r = self.client.post(
            f"{API}/transfers/",
            {"fromAccountId": self.canara, "toAccountId": self.cash, "amount": rupees(500), "date": "2026-12-10"},
            format="json",
        )
        r = self.patch(r.json()["id"], {"fromAccountId": self.cash, "toAccountId": self.canara, "amount": rupees(100), "date": "2026-12-10"})
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(r.json()["description"], "Cash in hand → Canara")
        self.assertEqual(self.balance(self.cash), rupees(400))
        self.assert_totals_match()

    def test_delete_expense_restores_balance(self):
        txn = self.expense(rupees(250), [{"accountId": self.cash, "amount": rupees(250)}]).json()
        self.assertIsNone(txn["lockedReason"])
        self.assertEqual(self.client.delete(f"{API}/transactions/{txn['id']}/").status_code, 204)
        self.assertEqual(self.balance(self.cash), rupees(500))
        self.assert_totals_match()

    def test_salary_and_bill_payments_are_locked(self):
        salary = Transaction.objects.get(user=self.user, source="salary")
        r = self.client.delete(f"{API}/transactions/{salary.id}/")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Salary page", str(r.json()))
        bill = self.add_commitment("Rent", rupees(8000), "2026-12-05")
        self.client.patch(f"{API}/commitments/{bill}/", {"status": "paid", "paidOn": "2026-12-05"}, format="json")
        payment = Transaction.objects.get(user=self.user, commitment_id=bill)
        listed = self.client.get(f"{API}/transactions/{payment.id}/").json()
        self.assertIn("Commitments page", listed["lockedReason"])
        self.assertEqual(self.patch(payment.id, self.body()).status_code, 400)

    def test_other_users_transactions_are_hidden(self):
        other = Transaction.objects.create(user=User.objects.create_user(email="other@example.test", password="x-strong-pass-123"), type="expense", amount=1, description="x", date="2026-12-10")
        self.assertEqual(self.client.delete(f"{API}/transactions/{other.id}/").status_code, 404)
