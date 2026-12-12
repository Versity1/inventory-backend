"""PostgreSQL DDL built against historical migration models, never live model imports."""

import hashlib

from django.db.migrations.operations.base import Operation

IMMUTABLE_TABLES = (
    "accounting_journalentry",
    "accounting_journalline",
    "accounting_journalreversal",
    "accounting_paymentallocation",
    "accounting_paymentreversal",
    "accounting_allocationreversal",
    "accounting_yearendclose",
    "accounting_bankreconciliation",
    "audit_auditevent",
    "documents_approval",
    "documents_linematch",
    "inventory_stockmovement",
    "inventory_stockmovementline",
    "inventory_inventoryvalueadjustment",
    "inventory_reservationevent",
    "taxation_taxtransaction",
    "taxation_taxreturnsnapshot",
)


class PostgreSQLRunSQL(Operation):
    """Vendor-gated, reversible SQL generators; common ORM migration state is unchanged."""

    reduces_to_sql = True
    reversible = True

    def __init__(self, forward, reverse):
        self.forward, self.reverse = forward, reverse

    def state_forwards(self, app_label, state):
        pass

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            self.forward(to_state.apps, schema_editor)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            self.reverse(from_state.apps, schema_editor)

    def deconstruct(self):
        return (self.__class__.__name__, [], {"forward": self.forward, "reverse": self.reverse})

    def describe(self):
        return "Install PostgreSQL tenant, immutability, transaction and journal constraints"


def _foreign_keys(apps):
    for model in apps.get_models():
        fields = {field.name for field in model._meta.fields}
        if "organization" not in fields:
            continue
        for field in model._meta.fields:
            if not (field.many_to_one or field.one_to_one) or field.name == "organization":
                continue
            target = field.remote_field.model
            if "organization" not in {item.name for item in target._meta.fields}:
                continue
            name = (
                "tenant_"
                + hashlib.sha256(f"{model._meta.db_table}.{field.column}".encode()).hexdigest()[:16]
            )
            yield model._meta.db_table, field.column, target._meta.db_table, name


FUNCTIONS = r"""
CREATE FUNCTION versity_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'versity_immutable: posted evidence cannot be updated or deleted'
    USING ERRCODE = '23514';
END; $$;

CREATE FUNCTION versity_transaction_token() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.transaction_token := pg_current_xact_id()::text;
  RETURN NEW;
END; $$;

CREATE FUNCTION versity_append_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE token text; parent_id uuid;
BEGIN
  parent_id := (to_jsonb(NEW) ->> TG_ARGV[1])::uuid;
  EXECUTE format('SELECT transaction_token FROM %I WHERE id = $1', TG_ARGV[0])
    INTO token USING parent_id;
  IF token IS DISTINCT FROM pg_current_xact_id()::text THEN
    RAISE EXCEPTION 'versity_append_guard: header belongs to another transaction'
      USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END; $$;

CREATE FUNCTION versity_check_journal() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target uuid; count_lines bigint; debit numeric; credit numeric; source_status text;
BEGIN
  IF TG_TABLE_NAME = 'accounting_journalentry' THEN target := NEW.id;
  ELSE target := NEW.entry_id; END IF;
  SELECT count(*), coalesce(sum(debit_minor),0), coalesce(sum(credit_minor),0)
    INTO count_lines, debit, credit FROM accounting_journalline WHERE entry_id = target;
  SELECT d.status INTO source_status FROM accounting_journalentry j
    JOIN documents_document d ON j.source_id = d.id WHERE j.id = target;
  IF count_lines < 2 OR debit <> credit OR source_status <> 'POSTED' THEN
    RAISE EXCEPTION 'versity_journal_balance: incomplete, unbalanced or unposted source'
      USING ERRCODE = '23514';
  END IF;
  RETURN NULL;
END; $$;

CREATE FUNCTION versity_check_movement() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source_status text;
BEGIN
  SELECT status INTO source_status FROM documents_document WHERE id=NEW.document_id;
  IF NOT EXISTS (SELECT 1 FROM inventory_stockmovementline WHERE movement_id=NEW.id)
     OR source_status <> 'POSTED' THEN
    RAISE EXCEPTION 'versity_movement: incomplete movement or unposted source'
      USING ERRCODE='23514';
  END IF;
  RETURN NULL;
END; $$;

CREATE FUNCTION versity_document_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.posted_at IS NOT NULL THEN
    RAISE EXCEPTION 'versity_document_guard: posted document is immutable' USING ERRCODE='23514';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END; $$;

CREATE FUNCTION versity_document_line_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'INSERT' AND EXISTS (
      SELECT 1 FROM documents_document WHERE id=OLD.document_id AND posted_at IS NOT NULL
  ) THEN
    RAISE EXCEPTION 'versity_document_line_guard: posted lines are immutable' USING ERRCODE='23514';
  END IF;
  IF TG_OP <> 'DELETE' AND EXISTS (
      SELECT 1 FROM documents_document WHERE id=NEW.document_id AND posted_at IS NOT NULL
  ) THEN
    RAISE EXCEPTION 'versity_document_line_guard: cannot append to posted document' USING ERRCODE='23514';
  END IF;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END; $$;

CREATE FUNCTION versity_tax_rule_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'INSERT' AND OLD.approved_at IS NOT NULL THEN
    RAISE EXCEPTION 'versity_tax_rule_guard: approved tax rule is immutable' USING ERRCODE='23514';
  END IF;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF;
  IF NEW.approved_at IS NOT NULL THEN
    PERFORM 1 FROM taxation_taxcode WHERE id=NEW.tax_code_id FOR UPDATE;
    IF EXISTS (
      SELECT 1 FROM taxation_taxruleversion r WHERE r.tax_code_id=NEW.tax_code_id
        AND r.id<>NEW.id AND r.approved_at IS NOT NULL
        AND r.effective_from<=coalesce(NEW.effective_to,'infinity'::date)
        AND coalesce(r.effective_to,'infinity'::date)>=NEW.effective_from
    ) THEN
      RAISE EXCEPTION 'versity_tax_overlap: approved effective ranges overlap' USING ERRCODE='23514';
    END IF;
  END IF;
  RETURN NEW;
END; $$;

CREATE FUNCTION versity_tax_component_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'INSERT' AND EXISTS (
    SELECT 1 FROM taxation_taxruleversion WHERE id=OLD.rule_id AND approved_at IS NOT NULL
  ) THEN RAISE EXCEPTION 'versity_tax_component_guard: published component immutable' USING ERRCODE='23514'; END IF;
  IF TG_OP <> 'DELETE' AND EXISTS (
    SELECT 1 FROM taxation_taxruleversion WHERE id=NEW.rule_id AND approved_at IS NOT NULL
  ) THEN RAISE EXCEPTION 'versity_tax_component_guard: published component immutable' USING ERRCODE='23514'; END IF;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END; $$;
"""


def install(apps, schema_editor):
    quote = schema_editor.quote_name
    for table, column, target, name in _foreign_keys(apps):
        schema_editor.execute(
            f"ALTER TABLE {quote(table)} ADD CONSTRAINT {quote(name)} "
            f"FOREIGN KEY (organization_id,{quote(column)}) "
            f"REFERENCES {quote(target)} (organization_id,id) DEFERRABLE INITIALLY IMMEDIATE"
        )
    schema_editor.execute(FUNCTIONS, params=None)
    for table in IMMUTABLE_TABLES:
        schema_editor.execute(
            f"CREATE TRIGGER versity_no_mutation BEFORE UPDATE OR DELETE ON {quote(table)} "
            "FOR EACH ROW EXECUTE FUNCTION versity_immutable()"
        )
    for table in ["accounting_journalentry", "inventory_stockmovement"]:
        schema_editor.execute(
            f"CREATE TRIGGER versity_assign_transaction BEFORE INSERT ON {quote(table)} "
            "FOR EACH ROW EXECUTE FUNCTION versity_transaction_token()"
        )
    for table, parent, column in [
        ("accounting_journalline", "accounting_journalentry", "entry_id"),
        ("inventory_stockmovementline", "inventory_stockmovement", "movement_id"),
    ]:
        schema_editor.execute(
            f"CREATE TRIGGER versity_same_transaction BEFORE INSERT ON {quote(table)} "
            f"FOR EACH ROW EXECUTE FUNCTION versity_append_guard('{parent}','{column}')"
        )
    for table in ["accounting_journalentry", "accounting_journalline"]:
        schema_editor.execute(
            f"CREATE CONSTRAINT TRIGGER versity_journal_complete AFTER INSERT ON {quote(table)} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION versity_check_journal()"
        )
    schema_editor.execute(
        "CREATE CONSTRAINT TRIGGER versity_movement_complete AFTER INSERT ON inventory_stockmovement "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION versity_check_movement()"
    )
    for table, events, function in [
        ("documents_document", "UPDATE OR DELETE", "versity_document_guard"),
        ("documents_documentline", "INSERT OR UPDATE OR DELETE", "versity_document_line_guard"),
        ("taxation_taxruleversion", "INSERT OR UPDATE OR DELETE", "versity_tax_rule_guard"),
        ("taxation_taxcomponent", "INSERT OR UPDATE OR DELETE", "versity_tax_component_guard"),
    ]:
        schema_editor.execute(
            f"CREATE TRIGGER versity_guard BEFORE {events} ON {quote(table)} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )


def uninstall(apps, schema_editor):
    quote = schema_editor.quote_name
    for table, _column, _target, name in _foreign_keys(apps):
        schema_editor.execute(f"ALTER TABLE {quote(table)} DROP CONSTRAINT IF EXISTS {quote(name)}")
    for function in [
        "versity_immutable",
        "versity_transaction_token",
        "versity_append_guard",
        "versity_check_journal",
        "versity_check_movement",
        "versity_document_guard",
        "versity_document_line_guard",
        "versity_tax_rule_guard",
        "versity_tax_component_guard",
    ]:
        schema_editor.execute(f"DROP FUNCTION IF EXISTS {function}() CASCADE")
