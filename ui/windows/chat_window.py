import asyncio
import html
import json
import secrets
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QSplitter,
    QTextEdit,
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
        self._stream_had_error = False
        self.history_store = ChatHistoryStore(self.config_manager.config_dir)
        self.history_dialog = None

        self.setWindowTitle("Chat")
        self.resize(920, 720)
        self._build_ui()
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

        self.transcript = QTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setPlaceholderText("Conversation")
        splitter.addWidget(self.transcript)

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
        self._stream_had_error = False
        self._parser.reset()
        self.transcript.clear()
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
        self._append_transcript("You", user_text)
        self._assistant_answer = ""
        self._assistant_thinking = ""
        self._assistant_rendered = False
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

        if self._assistant_answer:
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

    def _append_transcript(self, speaker: str, text: str) -> None:
        self.transcript.append(
            f"<p><b>{html.escape(speaker)}:</b><br>{html.escape(text).replace(chr(10), '<br>')}</p>"
        )
        self.transcript.verticalScrollBar().setValue(self.transcript.verticalScrollBar().maximum())

    def _render_assistant_progress(self) -> None:
        self._assistant_rendered = True
        self._render_messages(extra_assistant=self._assistant_answer)

    def _render_messages(self, extra_assistant: str | None = None) -> None:
        plain = []
        for item in self.messages:
            speaker = "You" if item.get("role") == "user" else "Assistant"
            plain.append((speaker, item.get("content") or ""))
        if extra_assistant is not None:
            plain.append(("Assistant", extra_assistant))
        self.transcript.clear()
        for speaker, text in plain:
            self._append_transcript(speaker, text)

    def closeEvent(self, event) -> None:
        if self._abort_event is not None:
            self._abort_event.set()
        self.closed.emit()
        super().closeEvent(event)
