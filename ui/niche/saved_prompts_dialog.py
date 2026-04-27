from __future__ import annotations

import copy
import uuid
from datetime import datetime, timezone
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from utils.saved_prompts import get_saved_prompts, set_saved_prompts


class SavedPromptsDialog(QDialog):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self._prompts: list[dict[str, Any]] = copy.deepcopy(get_saved_prompts(config_manager))
        self._current_id: str | None = None

        self.setWindowTitle("Saved Prompts")
        self.resize(820, 560)
        self._build_ui()
        self._reload_list()
        if self._prompts:
            self.list_widget.setCurrentRow(0)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        self.list_widget = QListWidget()
        self.list_widget.currentItemChanged.connect(self._on_current_changed)
        left_layout.addWidget(self.list_widget, 1)

        left_buttons = QHBoxLayout()
        self.add_button = QPushButton("Add")
        self.add_button.clicked.connect(self._add_prompt)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self._delete_prompt)
        left_buttons.addWidget(self.add_button)
        left_buttons.addWidget(self.delete_button)
        left_layout.addLayout(left_buttons)
        splitter.addWidget(left)

        right = QWidget()
        form = QVBoxLayout(right)
        form.setContentsMargins(10, 0, 0, 0)
        form.setSpacing(8)

        form.addWidget(QLabel("Name"))
        self.name_input = QLineEdit()
        self.name_input.textEdited.connect(self._write_current_from_editor)
        form.addWidget(self.name_input)

        self.starting_checkbox = QCheckBox("Show in Start Chat menu")
        self.starting_checkbox.stateChanged.connect(self._write_current_from_editor)
        form.addWidget(self.starting_checkbox)

        form.addWidget(QLabel("Prompt"))
        self.text_input = QPlainTextEdit()
        self.text_input.textChanged.connect(self._write_current_from_editor)
        form.addWidget(self.text_input, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)

        root.addWidget(splitter, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _reload_list(self) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for prompt in self._prompts:
            item = QListWidgetItem(str(prompt.get("name") or "Untitled Prompt"))
            if prompt.get("is_starting_prompt"):
                item.setText(f"{item.text()}  (start)")
            item.setData(Qt.UserRole, prompt.get("id"))
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self.delete_button.setEnabled(bool(self._prompts))

    def _on_current_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self._load_editor(str(current.data(Qt.UserRole)) if current else None)

    def _load_editor(self, prompt_id: str | None) -> None:
        self._current_id = prompt_id
        prompt = self._find(prompt_id)
        enabled = prompt is not None
        for widget in (self.name_input, self.text_input, self.starting_checkbox):
            widget.blockSignals(True)
            widget.setEnabled(enabled)

        self.name_input.setText(str(prompt.get("name") or "") if prompt else "")
        self.text_input.setPlainText(str(prompt.get("text") or "") if prompt else "")
        self.starting_checkbox.setChecked(bool(prompt.get("is_starting_prompt")) if prompt else False)

        for widget in (self.name_input, self.text_input, self.starting_checkbox):
            widget.blockSignals(False)

    def _find(self, prompt_id: str | None) -> dict[str, Any] | None:
        for prompt in self._prompts:
            if prompt.get("id") == prompt_id:
                return prompt
        return None

    def _write_current_from_editor(self) -> None:
        prompt = self._find(self._current_id)
        if prompt is None:
            return
        prompt["name"] = self.name_input.text().strip() or "Untitled Prompt"
        prompt["text"] = self.text_input.toPlainText()
        prompt["is_starting_prompt"] = self.starting_checkbox.isChecked()
        prompt["updated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

        row = self.list_widget.currentRow()
        self._reload_list()
        if row >= 0:
            self.list_widget.setCurrentRow(row)

    def _add_prompt(self) -> None:
        prompt = {
            "id": uuid.uuid4().hex,
            "name": "New Prompt",
            "text": "",
            "is_starting_prompt": False,
            "sort_order": len(self._prompts),
            "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
        self._prompts.append(prompt)
        self._reload_list()
        self.list_widget.setCurrentRow(self.list_widget.count() - 1)
        self.name_input.setFocus()
        self.name_input.selectAll()

    def _delete_prompt(self) -> None:
        prompt = self._find(self._current_id)
        if prompt is None:
            return
        if QMessageBox.question(self, "Delete Prompt", f"Delete '{prompt.get('name')}'?") != QMessageBox.Yes:
            return
        self._prompts = [item for item in self._prompts if item.get("id") != self._current_id]
        self._current_id = None
        self._reload_list()
        if self._prompts:
            self.list_widget.setCurrentRow(0)
        else:
            self._load_editor(None)

    def _save(self) -> None:
        self._write_current_from_editor()
        set_saved_prompts(self.config_manager, self._prompts)
        self.accept()
