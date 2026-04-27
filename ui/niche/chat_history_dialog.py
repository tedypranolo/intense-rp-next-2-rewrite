from __future__ import annotations

import html
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from storage.chat_history_store import ChatHistoryStore


class ChatHistoryDialog(QDialog):
    def __init__(
        self,
        store: ChatHistoryStore,
        parent=None,
        fork_callback: Callable[[str, int | None], None] | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.fork_callback = fork_callback
        self._sessions: list[dict] = []
        self._current_session_id: str | None = None

        self.setWindowTitle("Chat History")
        self.resize(920, 620)
        self._build_ui()
        self._reload_sessions()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search")
        self.search_input.textChanged.connect(self._reload_sessions)
        toolbar.addWidget(self.search_input, 1)

        self.rename_button = QPushButton("Rename")
        self.rename_button.clicked.connect(self._rename_current)
        toolbar.addWidget(self.rename_button)

        self.export_button = QPushButton("Export Markdown")
        self.export_button.clicked.connect(self._export_current)
        toolbar.addWidget(self.export_button)
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Horizontal)
        self.session_list = QListWidget()
        self.session_list.currentItemChanged.connect(self._on_session_changed)
        splitter.addWidget(self.session_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        self.transcript = QTextBrowser()
        self.transcript.setReadOnly(True)
        self.transcript.setOpenLinks(False)
        self.transcript.anchorClicked.connect(self._on_anchor_clicked)
        right_layout.addWidget(self.transcript, 1)

        self.fork_button = QPushButton("Fork From Selected Assistant Reply")
        self.fork_button.clicked.connect(self._fork_current)
        right_layout.addWidget(self.fork_button)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, 1)

    def _reload_sessions(self) -> None:
        current = self._current_session_id
        self._sessions = self.store.list_sessions(self.search_input.text())
        self.session_list.blockSignals(True)
        self.session_list.clear()
        selected_row = -1
        for row, session in enumerate(self._sessions):
            item = QListWidgetItem(str(session.get("title") or "Untitled Chat"))
            item.setData(Qt.UserRole, session.get("id"))
            self.session_list.addItem(item)
            if session.get("id") == current:
                selected_row = row
        self.session_list.blockSignals(False)
        if selected_row >= 0:
            self.session_list.setCurrentRow(selected_row)
        elif self._sessions:
            self.session_list.setCurrentRow(0)
        else:
            self._current_session_id = None
            self.transcript.clear()
        self._sync_buttons()

    def _on_session_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self._current_session_id = str(current.data(Qt.UserRole)) if current else None
        self._render_current()
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has_session = bool(self._current_session_id)
        self.rename_button.setEnabled(has_session)
        self.export_button.setEnabled(has_session)
        self.fork_button.setEnabled(has_session and self.fork_callback is not None)

    def _render_current(self) -> None:
        if not self._current_session_id:
            self.transcript.clear()
            return
        parts: list[str] = []
        for message in self.store.get_messages(self._current_session_id):
            seq = int(message.get("seq") or 0)
            role = html.escape(str(message.get("role") or "message").title())
            content = html.escape(str(message.get("content_text") or "")).replace("\n", "<br>")
            thinking = html.escape(str(message.get("thinking_text") or "")).replace("\n", "<br>")
            anchor = f'<a name="seq-{seq}"></a>'
            parts.append(f"{anchor}<p><b>{role}</b>")
            if str(message.get("role") or "") == "assistant":
                parts.append(f' <a href="fork:{seq}">fork</a>')
            parts.append(f"<br>{content}</p>")
            if thinking:
                parts.append(f"<p><i>Thinking</i><br>{thinking}</p>")
        self.transcript.setHtml("".join(parts))

    def _on_anchor_clicked(self, url) -> None:
        text = url.toString()
        if text.startswith("fork:"):
            try:
                seq = int(text.split(":", 1)[1])
            except Exception:
                seq = None
            self._fork_current(seq)

    def _rename_current(self) -> None:
        if not self._current_session_id:
            return
        title, ok = QInputDialog.getText(self, "Rename Chat", "Title:")
        if not ok:
            return
        self.store.rename_session(self._current_session_id, title)
        self._reload_sessions()

    def _export_current(self) -> None:
        if not self._current_session_id:
            return
        path, _filter = QFileDialog.getSaveFileName(self, "Export Markdown", str(Path.home() / "chat.md"), "Markdown (*.md)")
        if not path:
            return
        try:
            Path(path).write_text(self.store.export_markdown(self._current_session_id), encoding="utf-8")
        except Exception as exc:
            QMessageBox.warning(self, "Export Markdown", str(exc))

    def _fork_current(self, seq: int | None = None) -> None:
        if self._current_session_id and self.fork_callback:
            self.fork_callback(self._current_session_id, seq)
            self.accept()
