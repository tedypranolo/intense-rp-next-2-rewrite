import asyncio
import json
import secrets
from typing import Any

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QStyle,
    QSplitter,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from api import ChatCompletionRequest, Message
from storage.chat_history_store import ChatHistoryStore
from ui.core.brand import BrandColors
from ui.core.icons import IconType, IconUtils
from ui.niche.chat_history_dialog import ChatHistoryDialog
from utils.saved_prompts import find_prompt, get_saved_prompts
from utils.logger import Logger


class ChatMessageModel(QAbstractListModel):
    RoleRole = Qt.UserRole + 1
    TextRole = Qt.UserRole + 2
    SpeakerRole = Qt.UserRole + 3
    DraftRole = Qt.UserRole + 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[dict[str, Any]] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        item = self._items[index.row()]
        if role == Qt.DisplayRole:
            return item.get("text", "")
        if role == self.RoleRole:
            return item.get("role", "")
        if role == self.TextRole:
            return item.get("text", "")
        if role == self.SpeakerRole:
            role_name = str(item.get("role") or "assistant")
            if role_name == "user":
                return "You"
            if role_name == "system":
                return "System"
            return "Assistant"
        if role == self.DraftRole:
            return bool(item.get("draft"))
        return None

    def append_message(self, role: str, text: str, *, draft: bool = False) -> int:
        row = len(self._items)
        self.beginInsertRows(QModelIndex(), row, row)
        self._items.append({"role": str(role or "assistant"), "text": str(text or ""), "draft": bool(draft)})
        self.endInsertRows()
        return row

    def update_message(self, row: int, text: str, *, draft: bool | None = None) -> None:
        if not (0 <= row < len(self._items)):
            return
        self._items[row]["text"] = str(text or "")
        if draft is not None:
            self._items[row]["draft"] = bool(draft)
        index = self.index(row, 0)
        self.dataChanged.emit(index, index, [Qt.DisplayRole, self.TextRole, self.DraftRole])

    def clear(self) -> None:
        if not self._items:
            return
        self.beginResetModel()
        self._items.clear()
        self.endResetModel()

    def text_at(self, row: int) -> str:
        if not (0 <= row < len(self._items)):
            return ""
        return str(self._items[row].get("text") or "")

    def transcript_through(self, row: int) -> str:
        lines: list[str] = []
        for item in self._items[: row + 1]:
            role_name = str(item.get("role") or "assistant")
            if role_name == "user":
                speaker = "You"
            elif role_name == "system":
                speaker = "System"
            else:
                speaker = "Assistant"
            text = str(item.get("text") or "")
            if text:
                lines.append(f"{speaker}:\n{text}")
        return "\n\n".join(lines)


class ChatMessageDelegate(QStyledItemDelegate):
    _margin_x = 12
    _margin_y = 10
    _header_gap = 6

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        painter.save()
        role = str(index.data(ChatMessageModel.RoleRole) or "assistant")
        speaker = str(index.data(ChatMessageModel.SpeakerRole) or "")
        text = str(index.data(ChatMessageModel.TextRole) or "")
        draft = bool(index.data(ChatMessageModel.DraftRole))

        bg = QColor("#263242" if role == "user" else "#252526")
        if option.state & QStyle.StateFlag.State_Selected:
            bg = QColor(BrandColors.ITEM_SELECTED)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            bg = QColor(BrandColors.ITEM_HOVER)

        rect = option.rect.adjusted(6, 4, -6, -4)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 6, 6)

        header_font = QFont(option.font)
        header_font.setBold(True)
        header_rect = rect.adjusted(self._margin_x, self._margin_y, -44, 0)
        header_rect.setHeight(option.fontMetrics.height() + 2)
        painter.setPen(QColor(BrandColors.TEXT_SOFT if draft else BrandColors.TEXT_PRIMARY))
        painter.setFont(header_font)
        painter.drawText(header_rect, Qt.AlignLeft | Qt.AlignVCenter, speaker)

        body_font = QFont(option.font)
        painter.setFont(body_font)
        painter.setPen(QColor(BrandColors.TEXT_SOFT))
        body_rect = rect.adjusted(
            self._margin_x,
            self._margin_y + header_rect.height() + self._header_gap,
            -self._margin_x,
            -self._margin_y,
        )
        painter.drawText(body_rect, Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop, text)
        painter.restore()

    def sizeHint(self, option, index: QModelIndex):
        text = str(index.data(ChatMessageModel.TextRole) or "")
        view_width = int(option.rect.width())
        if view_width <= 0 and option.widget is not None:
            view_width = int(option.widget.width())
        width = max(160, view_width - 48)
        body_rect = option.fontMetrics.boundingRect(
            0,
            0,
            width,
            200000,
            Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop,
            text or " ",
        )
        header_height = option.fontMetrics.height() + 2
        height = self._margin_y * 2 + header_height + self._header_gap + max(option.fontMetrics.height(), body_rect.height())
        return QSize(max(160, view_width), height + 8)


class ThinkingStreamParser:
    def __init__(self) -> None:
        self._buffer = ""
        self._in_think = False

    def reset(self) -> None:
        self._buffer = ""
        self._in_think = False

    def feed(self, text: str) -> tuple[str, str]:
        self._buffer += str(text or "")
        thinking_parts: list[str] = []
        answer_parts: list[str] = []

        while self._buffer:
            if self._in_think:
                end_idx = self._buffer.find("</think>")
                if end_idx < 0:
                    keep = max(0, len("</think>") - 1)
                    if len(self._buffer) <= keep:
                        break
                    thinking_parts.append(self._buffer[:-keep])
                    self._buffer = self._buffer[-keep:]
                    break
                thinking_parts.append(self._buffer[:end_idx])
                self._buffer = self._buffer[end_idx + len("</think>") :]
                self._in_think = False
                continue

            start_idx = self._buffer.find("<think>")
            if start_idx < 0:
                keep = max(0, len("<think>") - 1)
                if len(self._buffer) <= keep:
                    break
                answer_parts.append(self._buffer[:-keep])
                self._buffer = self._buffer[-keep:]
                break
            answer_parts.append(self._buffer[:start_idx])
            self._buffer = self._buffer[start_idx + len("<think>") :]
            self._in_think = True

        return "".join(thinking_parts), "".join(answer_parts)

    def flush(self) -> tuple[str, str]:
        if not self._buffer:
            return "", ""
        text = self._buffer
        self._buffer = ""
        if self._in_think:
            return text, ""
        return "", text


class ChatWindow(QMainWindow):
    closed = Signal()

    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.runtime_api = None
        self.session_id = secrets.token_hex(8)
        self.thread_started = False
        self.messages: list[dict[str, str]] = []
        self._stream_task: asyncio.Task | None = None
        self._abort_event: asyncio.Event | None = None
        self._parser = ThinkingStreamParser()
        self._assistant_answer = ""
        self._assistant_thinking = ""
        self._assistant_rendered = False
        self._assistant_row: int | None = None
        self._stream_had_error = False
        self.history_store = ChatHistoryStore(self.config_manager.config_dir)
        self.history_dialog = None
        self._hovered_message_row = -1

        self.setWindowTitle("Chat")
        self.resize(920, 720)
        self._build_ui()
        self._assistant_render_timer = QTimer(self)
        self._assistant_render_timer.setSingleShot(True)
        self._assistant_render_timer.setInterval(33)
        self._assistant_render_timer.timeout.connect(self._flush_assistant_render)
        self._sync_runtime_state()

    def _build_ui(self) -> None:
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        self.model_input = QLineEdit("deepseek-auto")
        self.model_input.setPlaceholderText("Model")
        self.model_input.setMinimumWidth(180)
        toolbar.addWidget(QLabel("Model"))
        toolbar.addWidget(self.model_input, 1)

        self.attach_button = QPushButton("Attach Current")
        IconUtils.apply_icon(self.attach_button, IconType.PLUS, BrandColors.TEXT_PRIMARY)
        self.attach_button.clicked.connect(self._on_attach_current)
        toolbar.addWidget(self.attach_button)

        self.prompts_button = QPushButton("Prompts")
        IconUtils.apply_icon(self.prompts_button, IconType.PLUS, BrandColors.TEXT_PRIMARY)
        self.prompts_button.clicked.connect(self._show_prompts_menu)
        toolbar.addWidget(self.prompts_button)

        self.history_button = QPushButton("History")
        IconUtils.apply_icon(self.history_button, "clock.svg", BrandColors.TEXT_PRIMARY)
        self.history_button.clicked.connect(self._open_history)
        toolbar.addWidget(self.history_button)

        self.new_thread_button = QPushButton("New Thread")
        IconUtils.apply_icon(self.new_thread_button, IconType.PLUS, BrandColors.TEXT_PRIMARY)
        self.new_thread_button.clicked.connect(self.new_thread)
        toolbar.addWidget(self.new_thread_button)

        layout.addLayout(toolbar)

        splitter = QSplitter(Qt.Vertical)

        self.message_model = ChatMessageModel(self)
        self.transcript = QListView()
        self.transcript.setModel(self.message_model)
        self.transcript.setItemDelegate(ChatMessageDelegate(self.transcript))
        self.transcript.setAlternatingRowColors(False)
        self.transcript.setLayoutMode(QListView.LayoutMode.Batched)
        self.transcript.setResizeMode(QListView.ResizeMode.Adjust)
        self.transcript.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.transcript.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.transcript.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.transcript.setMouseTracking(True)
        self.transcript.viewport().setMouseTracking(True)
        self.transcript.viewport().installEventFilter(self)
        self.transcript.selectionModel().currentChanged.connect(lambda *_args: self._position_copy_button())
        self.transcript.verticalScrollBar().valueChanged.connect(lambda *_args: self._position_copy_button())
        self.transcript.setStyleSheet(
            f"""
            QListView {{
                background: {BrandColors.WINDOW_BG};
                border: 1px solid {BrandColors.INPUT_BORDER};
                border-radius: 6px;
                outline: 0;
            }}
            """
        )
        splitter.addWidget(self.transcript)

        self.copy_button = QToolButton(self.transcript.viewport())
        self.copy_button.setAutoRaise(True)
        self.copy_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.copy_button.setToolTip("Copy message options")
        IconUtils.apply_icon(self.copy_button, "copy.svg", BrandColors.TEXT_PRIMARY, size=16)
        copy_menu = QMenu(self.copy_button)
        copy_message_action = copy_menu.addAction("Copy Message")
        copy_message_action.triggered.connect(self._copy_selected_message)
        copy_above_action = copy_menu.addAction("Copy All Above")
        copy_above_action.triggered.connect(self._copy_messages_above)
        self.copy_button.setMenu(copy_menu)
        self.copy_button.hide()

        self.thinking = QPlainTextEdit()
        self.thinking.setReadOnly(True)
        self.thinking.setMaximumHeight(180)
        self.thinking.setPlaceholderText("Thinking")
        splitter.addWidget(self.thinking)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        self.input_box = QPlainTextEdit()
        self.input_box.setPlaceholderText("Message")
        self.input_box.setMinimumHeight(90)
        input_row.addWidget(self.input_box, 1)

        button_col = QVBoxLayout()
        self.send_button = QPushButton("Send")
        IconUtils.apply_icon(self.send_button, IconType.START, BrandColors.TEXT_PRIMARY)
        self.send_button.clicked.connect(self._on_send_clicked)
        button_col.addWidget(self.send_button)

        self.stop_button = QPushButton("Stop")
        IconUtils.apply_icon(self.stop_button, IconType.STOP, BrandColors.TEXT_PRIMARY)
        self.stop_button.clicked.connect(self._on_stop_clicked)
        button_col.addWidget(self.stop_button)
        button_col.addStretch(1)
        input_row.addLayout(button_col)

        layout.addLayout(input_row)
        self.status_label = QLabel("")
        layout.addWidget(self.status_label)
        self.setCentralWidget(root)

        self.send_shortcut_return = QShortcut(QKeySequence("Ctrl+Return"), self.input_box)
        self.send_shortcut_return.activated.connect(self._on_send_clicked)
        self.send_shortcut_enter = QShortcut(QKeySequence("Ctrl+Enter"), self.input_box)
        self.send_shortcut_enter.activated.connect(self._on_send_clicked)

    def set_runtime_api(self, runtime_api) -> None:
        self.runtime_api = runtime_api
        self._sync_runtime_state()

    def _sync_runtime_state(self) -> None:
        running = bool(self.runtime_api and getattr(getattr(self.runtime_api, "driver", None), "is_running", False))
        streaming = bool(self._stream_task and not self._stream_task.done())
        self.send_button.setEnabled(running and not streaming)
        self.stop_button.setEnabled(streaming)
        self.attach_button.setEnabled(running and not streaming)
        if not running:
            self.status_label.setText("Start services to send messages.")
        elif streaming:
            if not self.status_label.text():
                self.status_label.setText("Streaming...")
        elif self.status_label.text() in {"", "Queued...", "Streaming...", "Start services to send messages."}:
            self.status_label.setText("Ready")

    def _on_send_clicked(self) -> None:
        if self._stream_task and not self._stream_task.done():
            return
        self._stream_task = asyncio.create_task(self._send_current_message())
        self._stream_task.add_done_callback(lambda _task: self._sync_runtime_state())
        self._sync_runtime_state()

    def _on_stop_clicked(self) -> None:
        if self._abort_event is not None:
            self._abort_event.set()
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
        self._sync_runtime_state()

    def _on_attach_current(self) -> None:
        asyncio.create_task(self._attach_current_thread())

    async def _attach_current_thread(self) -> None:
        if self.runtime_api is None:
            return
        try:
            attached = await self.runtime_api.attach_current_deepseek_thread(self.session_id)
        except Exception as exc:
            Logger.warning(f"Chat window attach failed: {exc}")
            attached = False
        if attached:
            self.thread_started = True
            self.status_label.setText("Attached current DeepSeek thread.")
        else:
            QMessageBox.warning(self, "Attach Current", "No current DeepSeek chat could be attached.")

    def new_thread(self) -> None:
        if self._stream_task and not self._stream_task.done():
            return
        self.session_id = secrets.token_hex(8)
        self.thread_started = False
        self.messages.clear()
        self._assistant_answer = ""
        self._assistant_thinking = ""
        self._assistant_rendered = False
        if self._assistant_render_timer.isActive():
            self._assistant_render_timer.stop()
        self._assistant_row = None
        self._stream_had_error = False
        self._parser.reset()
        self.message_model.clear()
        self._hovered_message_row = -1
        self.copy_button.hide()
        self.thinking.clear()
        self.status_label.setText("Started a new in-app thread.")
        self.history_store.ensure_session(
            self.session_id,
            title="New Chat",
            source="local_chat_window",
            model=self.model_input.text().strip() or None,
        )

    def fill_prompt(self, prompt_text: str) -> None:
        text = str(prompt_text or "")
        if not text:
            return
        current = self.input_box.toPlainText()
        if current.strip():
            self.input_box.setPlainText(f"{current.rstrip()}\n\n{text}")
        else:
            self.input_box.setPlainText(text)
        self.input_box.setFocus()

    def send_prompt_text(self, prompt_text: str) -> None:
        self.fill_prompt(prompt_text)
        self._on_send_clicked()

    def send_saved_prompt(self, prompt_id: str) -> bool:
        prompt = find_prompt(self.config_manager, prompt_id)
        if not prompt:
            return False
        self.send_prompt_text(str(prompt.get("text") or ""))
        return True

    def _show_prompts_menu(self) -> None:
        menu = QMenu(self)
        prompts = get_saved_prompts(self.config_manager)
        if not prompts:
            action = menu.addAction("No saved prompts")
            action.setEnabled(False)
        for prompt in prompts:
            action = menu.addAction(str(prompt.get("name") or "Untitled Prompt"))
            action.triggered.connect(lambda _checked=False, p=prompt: self.fill_prompt(str(p.get("text") or "")))
        menu.exec(self.prompts_button.mapToGlobal(self.prompts_button.rect().bottomLeft()))

    def _open_history(self) -> None:
        if self.history_dialog and self.history_dialog.isVisible():
            self.history_dialog.activateWindow()
            self.history_dialog.raise_()
            return
        self.history_dialog = ChatHistoryDialog(self.history_store, parent=self, fork_callback=self._fork_history_session)
        self.history_dialog.finished.connect(lambda *_args: setattr(self, "history_dialog", None))
        self.history_dialog.open()

    def _fork_history_session(self, source_session_id: str, through_seq: int | None) -> None:
        messages = self.history_store.get_messages(source_session_id)
        if through_seq is not None:
            messages = [item for item in messages if int(item.get("seq") or 0) <= through_seq]
        if not messages:
            return

        self.new_thread()
        self.thread_started = False
        for item in messages:
            role = str(item.get("role") or "")
            content = str(item.get("content_text") or "")
            if role in {"system", "user", "assistant"}:
                self.messages.append({"role": role, "content": content})
                self.history_store.append_message(
                    self.session_id,
                    role,
                    content,
                    thinking=str(item.get("thinking_text") or "") or None,
                )
        self._render_messages()
        self.status_label.setText("Forked history into a new local thread.")

    async def _send_current_message(self) -> None:
        if self.runtime_api is None:
            self._sync_runtime_state()
            return

        user_text = self.input_box.toPlainText().strip()
        if not user_text:
            self._sync_runtime_state()
            return

        self.input_box.clear()
        self.messages.append({"role": "user", "content": user_text})
        title = user_text.splitlines()[0][:80] or "New Chat"
        self.history_store.ensure_session(
            self.session_id,
            title=title,
            source="local_chat_window",
            model=self.model_input.text().strip() or None,
        )
        self.history_store.append_message(self.session_id, "user", user_text)
        self._append_transcript("user", user_text)
        self._assistant_answer = ""
        self._assistant_thinking = ""
        self._assistant_rendered = False
        self._assistant_row = None
        self._stream_had_error = False
        self._parser.reset()
        self.thinking.clear()

        if self.thread_started:
            request_messages = [Message(role="user", content=user_text)]
        else:
            request_messages = [
                Message(role=item["role"], content=item["content"])
                for item in self.messages
                if item.get("role") in {"system", "user", "assistant"}
            ]

        request = ChatCompletionRequest(
            messages=request_messages,
            model=self.model_input.text().strip() or "deepseek-auto",
            stream=True,
            irp_session_id=self.session_id,
            irp_continue_thread=self.thread_started,
            irp_source="ui",
        )

        self.status_label.setText("Queued...")
        try:
            _entry, response_queue, abort_event = await self.runtime_api._enqueue_chat_request(request)
        except Exception as exc:
            self.status_label.setText("Request failed.")
            QMessageBox.warning(self, "Chat", str(exc))
            return

        self._abort_event = abort_event
        self.status_label.setText("Streaming...")
        try:
            while True:
                chunk = await response_queue.get()
                if chunk is None:
                    break
                self._consume_chunk(chunk)
        except asyncio.CancelledError:
            abort_event.set()
            raise
        finally:
            self._abort_event = None

        thinking_tail, answer_tail = self._parser.flush()
        if thinking_tail:
            self._assistant_thinking += thinking_tail
            self.thinking.setPlainText(self._assistant_thinking)
        if answer_tail:
            self._assistant_answer += answer_tail
            self._render_assistant_progress()
        self._flush_assistant_render()

        if self._assistant_answer:
            self._finish_assistant_message()
            self.messages.append({"role": "assistant", "content": self._assistant_answer})
            self.history_store.append_message(
                self.session_id,
                "assistant",
                self._assistant_answer,
                thinking=self._assistant_thinking or None,
            )
        if not self._stream_had_error:
            self.thread_started = True
            self.status_label.setText("Ready")

    def _consume_chunk(self, chunk: Any) -> None:
        text = self._extract_delta_text(chunk)
        if not text:
            return
        thinking_delta, answer_delta = self._parser.feed(text)
        if thinking_delta:
            self._assistant_thinking += thinking_delta
            self.thinking.setPlainText(self._assistant_thinking)
            self.thinking.verticalScrollBar().setValue(self.thinking.verticalScrollBar().maximum())
        if answer_delta:
            self._assistant_answer += answer_delta
            self._render_assistant_progress()

    def _extract_delta_text(self, chunk: Any) -> str:
        if not isinstance(chunk, str) or not chunk.startswith("data:"):
            return ""
        payload_text = chunk[len("data:") :].strip()
        if not payload_text or payload_text == "[DONE]":
            return ""
        try:
            payload = json.loads(payload_text)
        except Exception:
            return ""
        if "error" in payload:
            error = payload.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            self._stream_had_error = True
            self.status_label.setText(str(message or "Request failed."))
            return ""
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        choice = choices[0] if isinstance(choices[0], dict) else {}
        delta = choice.get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("content"), str):
            return delta["content"]
        message = choice.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
        return ""

    def _append_transcript(self, role: str, text: str, *, draft: bool = False) -> int:
        row = self.message_model.append_message(role, text, draft=draft)
        self.transcript.scrollToBottom()
        self._position_copy_button()
        return row

    def _render_assistant_progress(self) -> None:
        self._assistant_rendered = True
        if not self._assistant_render_timer.isActive():
            self._assistant_render_timer.start()

    def _flush_assistant_render(self) -> None:
        if not self._assistant_rendered:
            return
        if self._assistant_render_timer.isActive():
            self._assistant_render_timer.stop()
        if self._assistant_row is None:
            self._assistant_row = self._append_transcript("assistant", self._assistant_answer, draft=True)
        else:
            self.message_model.update_message(self._assistant_row, self._assistant_answer, draft=True)
            self.transcript.scrollToBottom()
        self._assistant_rendered = False
        self._position_copy_button()

    def _finish_assistant_message(self) -> None:
        if self._assistant_row is not None:
            self.message_model.update_message(self._assistant_row, self._assistant_answer, draft=False)
        self._assistant_row = None

    def _render_messages(self, extra_assistant: str | None = None) -> None:
        self.message_model.clear()
        self._assistant_row = None
        for item in self.messages:
            role = item.get("role") or "assistant"
            self._append_transcript(role, item.get("content") or "")
        if extra_assistant is not None:
            self._assistant_row = self._append_transcript("assistant", extra_assistant, draft=True)

    def _message_row_for_copy(self) -> int:
        if self._hovered_message_row >= 0:
            return self._hovered_message_row
        current = self.transcript.currentIndex()
        if current.isValid():
            return current.row()
        return -1

    def _copy_selected_message(self) -> None:
        row = self._message_row_for_copy()
        text = self.message_model.text_at(row)
        if text:
            QApplication.clipboard().setText(text)

    def _copy_messages_above(self) -> None:
        row = self._message_row_for_copy()
        text = self.message_model.transcript_through(row)
        if text:
            QApplication.clipboard().setText(text)

    def _position_copy_button(self) -> None:
        row = self._message_row_for_copy()
        index = self.message_model.index(row, 0)
        if not index.isValid():
            self.copy_button.hide()
            return
        rect = self.transcript.visualRect(index)
        if not rect.isValid() or rect.bottom() < 0 or rect.top() > self.transcript.viewport().height():
            self.copy_button.hide()
            return
        size = self.copy_button.sizeHint()
        x = max(0, rect.right() - size.width() - 12)
        y = max(0, rect.top() + 10)
        self.copy_button.move(x, y)
        self.copy_button.show()
        self.copy_button.raise_()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.transcript.viewport():
            if event.type() == QEvent.Type.MouseMove:
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                index = self.transcript.indexAt(pos)
                self._hovered_message_row = index.row() if index.isValid() else -1
                self._position_copy_button()
            elif event.type() in {QEvent.Type.Leave, QEvent.Type.Resize}:
                if event.type() == QEvent.Type.Leave and not self.copy_button.underMouse():
                    self._hovered_message_row = -1
                self._position_copy_button()
        return super().eventFilter(watched, event)

    def closeEvent(self, event) -> None:
        if self._abort_event is not None:
            self._abort_event.set()
        self.closed.emit()
        super().closeEvent(event)
