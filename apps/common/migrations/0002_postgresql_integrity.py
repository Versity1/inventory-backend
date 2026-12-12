from django.db import migrations

from apps.common.db_integrity import PostgreSQLRunSQL, install, uninstall


class Migration(migrations.Migration):
    dependencies = [
        ("common", "0001_initial"),
        ("accounting", "0003_payment_purpose_paymentallocationdraft"),
        ("documents", "0003_document_fiscal_year_document_target_period_and_more"),
        ("inventory", "0001_initial"), ("catalog", "0002_initial"),
        ("organizations", "0001_initial"), ("taxation", "0001_initial"),
        ("audit", "0002_initial"), ("reporting", "0001_initial"),
    ]
    operations = [PostgreSQLRunSQL(install, uninstall)]
