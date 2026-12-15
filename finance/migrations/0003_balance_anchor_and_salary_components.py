"""
Replaces opening_balance/tracking_start with a balance anchor, and adds the
salary breakdown (components). Existing profiles keep their numbers:
  anchor amount = opening balance, anchor date = tracking start (a payday
  whose salary is still counted), one "Basic salary" component = salary.
"""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def forwards(apps, schema_editor):
    SalaryProfile = apps.get_model("finance", "SalaryProfile")
    SalaryComponent = apps.get_model("finance", "SalaryComponent")
    for profile in SalaryProfile.objects.all():
        profile.balance_anchor_amount = profile.opening_balance
        profile.balance_anchor_date = profile.tracking_start
        profile.anchor_includes_payday = False
        profile.save(update_fields=["balance_anchor_amount", "balance_anchor_date", "anchor_includes_payday"])
        SalaryComponent.objects.create(profile=profile, name="Basic salary", kind="earning", amount=profile.monthly_salary)


def backwards(apps, schema_editor):
    SalaryProfile = apps.get_model("finance", "SalaryProfile")
    for profile in SalaryProfile.objects.all():
        profile.opening_balance = profile.balance_anchor_amount
        profile.tracking_start = profile.balance_anchor_date
        profile.save(update_fields=["opening_balance", "tracking_start"])


class Migration(migrations.Migration):
    dependencies = [("finance", "0002_seed_categories")]

    operations = [
        migrations.AddField(
            model_name="salaryprofile",
            name="balance_anchor_amount",
            field=models.BigIntegerField(
                default=0,
                validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(1000000000)],
            ),
        ),
        migrations.AddField(model_name="salaryprofile", name="balance_anchor_date", field=models.DateField(null=True)),
        migrations.AddField(model_name="salaryprofile", name="balance_anchor_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="salaryprofile", name="anchor_includes_payday", field=models.BooleanField(default=False)),
        migrations.AddField(
            model_name="salaryprofile",
            name="save_first_percent",
            field=models.PositiveSmallIntegerField(default=0, validators=[django.core.validators.MaxValueValidator(90)]),
        ),
        migrations.CreateModel(
            name="SalaryComponent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=60)),
                ("kind", models.CharField(choices=[("earning", "Earning"), ("deduction", "Deduction")], default="earning", max_length=10)),
                (
                    "amount",
                    models.BigIntegerField(
                        validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(1000000000)]
                    ),
                ),
                ("sort_order", models.PositiveSmallIntegerField(default=0)),
                (
                    "profile",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="components", to="finance.salaryprofile"),
                ),
            ],
            options={"ordering": ["sort_order", "id"]},
        ),
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(model_name="salaryprofile", name="balance_anchor_date", field=models.DateField()),
        migrations.RemoveField(model_name="salaryprofile", name="opening_balance"),
        migrations.RemoveField(model_name="salaryprofile", name="tracking_start"),
    ]
