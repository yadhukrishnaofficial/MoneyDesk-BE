"""Seeds the shared reference categories. This is reference data, not sample data."""

from django.db import migrations

CATEGORIES = [
    # id, name, type, icon, color, selectable
    ("groceries", "Groceries", "expense", "groceries", "chart-1", True),
    ("dining", "Food & dining", "expense", "dining", "chart-3", True),
    ("transport", "Transport", "expense", "transport", "chart-5", True),
    ("shopping", "Shopping", "expense", "shopping", "chart-4", True),
    ("entertainment", "Entertainment", "expense", "entertainment", "chart-6", True),
    ("health", "Health", "expense", "health", "chart-2", True),
    ("housing", "Rent & housing", "expense", "housing", "chart-1", True),
    ("emi", "Loans & EMI", "expense", "emi", "chart-5", True),
    ("utilities", "Bills & utilities", "expense", "utilities", "chart-3", True),
    ("subscriptions", "Subscriptions", "expense", "subscriptions", "chart-6", True),
    ("savings", "Savings & investments", "expense", "savings", "chart-2", True),
    ("other", "Other", "expense", "other", "chart-7", True),
    ("salary", "Salary", "income", "salary", "chart-1", False),
    ("freelance", "Freelance", "income", "freelance", "chart-2", True),
    ("bonus", "Bonus", "income", "bonus", "chart-3", True),
    ("refund", "Refund", "income", "refund", "chart-5", True),
    ("other_income", "Other income", "income", "other", "chart-7", True),
]


def seed(apps, schema_editor):
    Category = apps.get_model("finance", "Category")
    for order, (cid, name, ctype, icon, color, selectable) in enumerate(CATEGORIES):
        Category.objects.update_or_create(
            id=cid,
            defaults={
                "name": name,
                "type": ctype,
                "icon": icon,
                "color": color,
                "sort_order": order,
                "is_user_selectable": selectable,
            },
        )


def unseed(apps, schema_editor):
    apps.get_model("finance", "Category").objects.filter(id__in=[c[0] for c in CATEGORIES]).delete()


class Migration(migrations.Migration):
    dependencies = [("finance", "0001_initial")]
    operations = [migrations.RunPython(seed, unseed)]
