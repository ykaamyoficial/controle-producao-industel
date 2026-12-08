from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from app.ui.process_form_dialog import ProcessFormDialog


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "app" / "data" / "controle_producao.db"


class ServiceSpy:
    def __init__(self):
        self.save_calls = []

    def save_process(self, *args, **kwargs):
        self.save_calls.append((args, kwargs))
        return 1


def reviewed_data() -> dict:
    return {
        "source": "nomus_pdf",
        "source_file_name": "proposta.pdf",
        "source_file_sha256": "a" * 64,
        "proposal_number": "CP05228",
        "client": "MNS ENGENHARIA",
        "site": "1101013505 - SP1FJ",
        "proposal_date": "2026-06-08",
        "delivery_deadline_raw": "7 DIAS",
        "delivery_deadline_needs_confirmation": True,
        "purchase_order": None,
        "lot": None,
        "items": [
            {
                "item_number": 1,
                "product_code": "450.983",
                "description": "VIGA METALICA I W200x15",
                "quantity": 1,
                "weight_kg": 69.5,
                "weight_needs_confirmation": False,
            },
            {
                "item_number": 2,
                "product_code": None,
                "description": "TUBO 76 X 3,75 X 3000MM",
                "quantity": 6,
                "weight_kg": None,
                "weight_needs_confirmation": True,
            },
        ],
        "warnings": [],
    }


class NomusFormTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.service = ServiceSpy()
        self.form = ProcessFormDialog(self.service)
        self.db_hash_before = self._db_hash() if DATABASE.exists() else None
        self.db_time_before = DATABASE.stat().st_mtime_ns if DATABASE.exists() else None

    def tearDown(self):
        self.form.close()

    @staticmethod
    def _db_hash():
        return hashlib.sha256(DATABASE.read_bytes()).hexdigest()

    def assert_database_unchanged(self):
        if self.db_hash_before is None:
            self.assertFalse(DATABASE.exists())
            return
        self.assertEqual(self._db_hash(), self.db_hash_before)
        self.assertEqual(DATABASE.stat().st_mtime_ns, self.db_time_before)

    def test_transfers_operational_fields_and_items(self):
        self.assertTrue(self.form.apply_import_data(reviewed_data()))
        self.assertEqual(self.form.fields["proposta"].text(), "CP05228")
        self.assertEqual(self.form.fields["cliente"].text(), "MNS ENGENHARIA")
        self.assertEqual(self.form.fields["obra_site"].text(), "1101013505 - SP1FJ")
        self.assertEqual(self.form.fields["data_entrada"].text(), "08/06/2026")
        self.assertEqual(self.form.items_table.rowCount(), 2)
        self.assertEqual(self.form.items_table.item(0, 1).text(), "450.983")
        self.assertEqual(self.form.items_table.item(1, 1).text(), "-")
        self.assertEqual(self.form.items_table.item(0, 3).text(), "1")
        self.assertEqual(self.form.items_table.item(1, 3).text(), "6")
        self.assertEqual(self.form.items_table.item(0, 4).text(), "69.5")
        self.assertEqual(self.form.items_table.item(1, 4).text(), "")
        self.assertEqual(self.service.save_calls, [])
        self.assertEqual(self.form.import_metadata["hash_sha256"], "a" * 64)
        self.assert_database_unchanged()

    def test_invalid_quantity_is_shown_and_refused_on_save(self):
        data = reviewed_data()
        data["items"][1]["quantity"] = 0
        self.assertTrue(self.form.apply_import_data(data))
        self.assertEqual(self.form.items_table.item(1, 3).text(), "0")
        self.assertIn("quantidade", self.form.import_notice.text())

        with patch("app.ui.process_form_dialog.QMessageBox.warning") as warning:
            self.form.save()

        self.assertIn("2", warning.call_args.args[2])
        self.assertEqual(self.service.save_calls, [])

    def test_fractional_quantity_counts_in_total_weight(self):
        data = reviewed_data()
        data["items"] = [{**data["items"][0], "quantity": 2.5, "weight_kg": 10}]
        self.assertTrue(self.form.apply_import_data(data))
        self.assertEqual(self.form.items_table.item(0, 3).text(), "2,5")
        self.assertEqual(self.form.fields["peso"].text(), "25")

    def test_relative_deadline_is_calculated_and_transferred(self):
        self.assertTrue(self.form.apply_import_data(reviewed_data()))
        self.assertEqual(self.form.fields["prazo_entrega"].text(), "15/06/2026")
        self.assertNotIn("nao foi transferido", self.form.import_notice.text())

    def test_confirmed_deadline_is_transferred(self):
        data = reviewed_data()
        data["delivery_deadline_raw"] = "2026-06-15"
        data["delivery_deadline_needs_confirmation"] = False
        self.assertTrue(self.form.apply_import_data(data))
        self.assertEqual(self.form.fields["prazo_entrega"].text(), "15/06/2026")

    def test_site_is_optional_when_transferring_imported_data(self):
        data = reviewed_data()
        data["site"] = ""
        self.assertTrue(self.form.apply_import_data(data))
        self.assertEqual(self.form.fields["obra_site"].text(), "")
        self.assertEqual(self.form.fields["proposta"].text(), "CP05228")

    def test_open_nomus_preview_transfers_prepared_data_to_form_without_intermediate_dialog(self):
        class FakeImportDialog:
            def __init__(self, parent=None, allow_pdf_selection=True):
                self.allow_pdf_selection = allow_pdf_selection
                self.prepared_data = None
                self._loaded_path = None

            def load_pdf(self, path):
                self._loaded_path = path
                return True

            def validate_import(self):
                self.prepared_data = reviewed_data()
                return True

            def collect_data(self):
                return reviewed_data()

        with patch(
            "app.ui.process_form_dialog.QFileDialog.getOpenFileName",
            return_value=("C:/tmp/proposta.pdf", "Documentos PDF (*.pdf)"),
        ), patch("app.ui.process_form_dialog.ProposalImportDialog", FakeImportDialog), patch.object(
            self.form, "_nomus_api_import_available", return_value=(False, "")
        ):
            self.form.open_nomus_preview()

        self.assertEqual(self.form.fields["proposta"].text(), "CP05228")
        self.assertEqual(self.form.fields["cliente"].text(), "MNS ENGENHARIA")
        self.assertEqual(self.form.fields["data_entrada"].text(), "08/06/2026")
        self.assertEqual(self.form.fields["prazo_entrega"].text(), "15/06/2026")
        self.assertEqual(self.form.items_table.rowCount(), 2)
        self.assertEqual(self.service.save_calls, [])

    def _pdf_flow(self, lookup_cls, answer=None):
        outcome = {"api_data": None}

        class FakeImportDialog:
            def __init__(self, parent=None, allow_pdf_selection=True, initial_data=None, **kwargs):
                self.initial_data = initial_data
                self.prepared_data = None

            def load_pdf(self, path):
                return True

            def validate_import(self):
                return True

            def collect_data(self):
                if self.initial_data is not None:
                    outcome["api_data"] = self.initial_data
                    return self.initial_data
                return reviewed_data()

        patches = [
            patch("app.ui.process_form_dialog.QFileDialog.getOpenFileName", return_value=("C:/tmp/p.pdf", "")),
            patch("app.ui.process_form_dialog.ProposalImportDialog", FakeImportDialog),
            patch("app.ui.process_form_dialog.NomusApiImportDialog", lookup_cls),
            patch.object(self.form, "_nomus_api_import_available", return_value=(True, "")),
        ]
        if answer is not None:
            patches.append(patch("app.ui.process_form_dialog.QMessageBox.question", return_value=answer))
        for item in patches:
            item.start()
        try:
            self.form.open_nomus_preview()
        finally:
            for item in reversed(patches):
                item.stop()
        return outcome

    def test_open_nomus_preview_uses_api_items_when_lookup_succeeds(self):
        calls = {}
        api_data = reviewed_data()
        api_data["items"] = [dict(item, quantity=1800) for item in api_data["items"]]

        class OkLookup:
            preview_payload = api_data
            standard_result = None

            def __init__(self, parent=None, initial_identifier="", auto_start=False):
                calls["identifier"] = initial_identifier
                calls["auto_start"] = auto_start

            def exec(self):
                return QDialog.Accepted

        outcome = self._pdf_flow(OkLookup)

        self.assertEqual(calls, {"identifier": "CP05228", "auto_start": True})
        self.assertIs(outcome["api_data"], api_data)
        self.assertEqual(self.form.items_table.rowCount(), len(api_data["items"]))

    def test_open_nomus_preview_falls_back_to_pdf_items_when_api_fails_and_user_accepts(self):
        class FailLookup:
            preview_payload = None
            standard_result = None

            def __init__(self, parent=None, initial_identifier="", auto_start=False):
                pass

            def exec(self):
                return QDialog.Rejected

        outcome = self._pdf_flow(FailLookup, answer=QMessageBox.Yes)

        self.assertIsNone(outcome["api_data"])
        self.assertEqual(self.form.fields["proposta"].text(), "CP05228")
        self.assertEqual(self.form.items_table.rowCount(), 2)

    def test_open_nomus_preview_imports_nothing_when_api_fails_and_user_declines(self):
        class FailLookup:
            preview_payload = None
            standard_result = None

            def __init__(self, parent=None, initial_identifier="", auto_start=False):
                pass

            def exec(self):
                return QDialog.Rejected

        self._pdf_flow(FailLookup, answer=QMessageBox.No)

        self.assertEqual(self.form.fields["proposta"].text(), "")
        self.assertEqual(self.form.items_table.rowCount(), 0)

    def test_open_nomus_preview_does_nothing_when_file_dialog_is_cancelled(self):
        with patch(
            "app.ui.process_form_dialog.QFileDialog.getOpenFileName",
            return_value=("", ""),
        ):
            self.form.open_nomus_preview()

        self.assertEqual(self.form.fields["proposta"].text(), "")
        self.assertEqual(self.form.items_table.rowCount(), 0)

    def test_missing_required_data_prevents_transfer(self):
        data = reviewed_data()
        data["client"] = ""
        with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok):
            self.assertFalse(self.form.apply_import_data(data))
        self.assertEqual(self.form.fields["proposta"].text(), "")
        self.assertEqual(self.service.save_calls, [])

    def test_existing_manual_data_requires_confirmation(self):
        self.form.fields["cliente"].setText("CLIENTE MANUAL")
        decisions = []
        result = self.form.apply_import_data(
            reviewed_data(),
            confirm_overwrite=lambda conflicts: decisions.append(conflicts) or False,
        )
        self.assertFalse(result)
        self.assertEqual(self.form.fields["cliente"].text(), "CLIENTE MANUAL")
        self.assertTrue(any("Cliente" in conflict for conflict in decisions[0]))

    def test_manual_total_weight_is_not_cleared_without_confirmation(self):
        self.form.fields["peso"].setText("999")
        captured = []
        self.assertFalse(
            self.form.apply_import_data(
                reviewed_data(),
                confirm_overwrite=lambda conflicts: captured.extend(conflicts) or False,
            )
        )
        self.assertEqual(self.form.fields["peso"].text(), "999")
        self.assertTrue(any("Peso total" in conflict for conflict in captured))

    def test_same_proposal_already_typed_generates_warning(self):
        self.form.fields["proposta"].setText("CP05228")
        captured = []
        self.assertFalse(
            self.form.apply_import_data(
                reviewed_data(),
                confirm_overwrite=lambda conflicts: captured.extend(conflicts) or False,
            )
        )
        self.assertTrue(any("mesmo numero" in conflict for conflict in captured))

    def test_same_proposal_typed_in_another_format_also_warns(self):
        self.form.fields["proposta"].setText("cp 5228")  # mesma chave de CP05228
        captured = []
        self.form.apply_import_data(reviewed_data(), confirm_overwrite=lambda conflicts: captured.extend(conflicts) or False)
        self.assertTrue(any("mesmo numero" in conflict for conflict in captured))

    def test_financial_fields_are_never_transferred(self):
        data = reviewed_data()
        data.update(
            {
                "price": 1920,
                "subtotal": 5220,
                "tax": "19%",
                "payment": "30 dias",
                "currency": "BRL",
            }
        )
        self.assertTrue(self.form.apply_import_data(data))
        serialized = json.dumps(
            {
                key: field.text()
                for key, field in self.form.fields.items()
                if hasattr(field, "text")
            },
            ensure_ascii=False,
        ).upper()
        for forbidden in ("1920", "5220", "19%", "30 DIAS", "BRL"):
            self.assertNotIn(forbidden, serialized)

    def test_save_service_is_called_only_after_explicit_save(self):
        self.assertTrue(self.form.apply_import_data(reviewed_data()))
        self.assertEqual(self.service.save_calls, [])
        self.form.save()
        self.assertEqual(len(self.service.save_calls), 1)


if __name__ == "__main__":
    unittest.main()
