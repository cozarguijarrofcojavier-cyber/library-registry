"""
kodi_tab.py — Pestaña Kodi para JCPlayer 5.1

Integración con addons Kodi instalados: Naranjito, Horus, AceStream Channels.

INTEGRACIÓN EN main_window.py:
    from jcplayer_kodi.kodi_tab import KodiTab

    kodi_tab = KodiTab()
    kodi_tab.play_url.connect(self._play_stream)   # conectar señal al player VLC
    self.tab_widget.addTab(kodi_tab, "Kodi")

    def _play_stream(self, url: str):
        media = self.vlc_instance.media_new(url)
        self.vlc_player.set_media(media)
        self.vlc_player.play()
"""

import os
from typing import List, Dict, Optional

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem,
    QLabel, QPushButton, QSplitter, QFrame, QLineEdit, QMessageBox,
    QProgressBar,
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QColor

from .kodi_addon_reader import (
    get_installed_addons,
    get_addon_channels,
    KODI_ADDONS_PATH,
)

# ─────────────────────────────────────────────────────────────────────────────


class _ChannelLoader(QThread):
    """Carga canales de un addon en background para no bloquear la UI."""

    channels_loaded = pyqtSignal(list)   # List[Dict]
    load_error = pyqtSignal(str)

    def __init__(self, addon_info: Dict, parent=None):
        super().__init__(parent)
        self.addon_info = addon_info

    def run(self):
        try:
            channels = get_addon_channels(self.addon_info)
            self.channels_loaded.emit(channels)
        except Exception as exc:
            self.load_error.emit(str(exc))


# ─────────────────────────────────────────────────────────────────────────────


class KodiTab(QWidget):
    """
    Widget pestaña Kodi.

    Señales:
        play_url(str)  — emitida cuando el usuario activa un canal.
                         El slot externo debe pasarla al reproductor VLC.
    """

    play_url = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_channels: List[Dict] = []
        self._current_addon: Optional[Dict] = None
        self._loader: Optional[_ChannelLoader] = None
        self._setup_ui()
        self._load_addons()

    # ── UI ────────────────────────────────────────────────────────────────────

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        # Barra de estado + barra de progreso
        self.status_label = QLabel("Iniciando…")
        self.status_label.setStyleSheet("color:#aaa;font-size:11px;")
        root.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximum(0)
        self.progress_bar.setMaximumHeight(3)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)

        splitter = QSplitter(Qt.Horizontal)
        root.addWidget(splitter)

        # ── Panel izquierdo: addons ──────────────────────────────────────────
        left = QFrame()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 2, 0)
        ll.setSpacing(2)

        lbl = QLabel("Addons")
        lbl.setStyleSheet("font-weight:bold;font-size:12px;")
        ll.addWidget(lbl)

        self.addon_list = QListWidget()
        self.addon_list.setMinimumWidth(150)
        self.addon_list.setMaximumWidth(220)
        self.addon_list.itemClicked.connect(self._on_addon_clicked)
        ll.addWidget(self.addon_list)

        btn_refresh = QPushButton("↺  Actualizar")
        btn_refresh.setMaximumHeight(24)
        btn_refresh.clicked.connect(self._load_addons)
        ll.addWidget(btn_refresh)

        splitter.addWidget(left)

        # ── Panel derecho: canales ───────────────────────────────────────────
        right = QFrame()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(2, 0, 0, 0)
        rl.setSpacing(2)

        header = QHBoxLayout()
        lbl2 = QLabel("Canales")
        lbl2.setStyleSheet("font-weight:bold;font-size:12px;")
        header.addWidget(lbl2)
        header.addStretch()
        self.count_label = QLabel("")
        self.count_label.setStyleSheet("color:#888;font-size:11px;")
        header.addWidget(self.count_label)
        rl.addLayout(header)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Buscar canal…")
        self.search_box.setMaximumHeight(26)
        self.search_box.textChanged.connect(self._filter_channels)
        rl.addWidget(self.search_box)

        self.channel_list = QListWidget()
        self.channel_list.itemDoubleClicked.connect(self._on_channel_double_clicked)
        rl.addWidget(self.channel_list)

        btn_play = QPushButton("▶  Reproducir")
        btn_play.setMaximumHeight(30)
        btn_play.setStyleSheet("font-weight:bold;")
        btn_play.clicked.connect(self._play_selected)
        rl.addWidget(btn_play)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

    # ── Carga de addons ───────────────────────────────────────────────────────

    def _load_addons(self):
        self.addon_list.clear()
        self.channel_list.clear()
        self._all_channels = []
        self.count_label.setText("")
        self.status_label.setText("Escaneando addons Kodi…")

        if not os.path.isdir(KODI_ADDONS_PATH):
            self.status_label.setText(
                f"Kodi no encontrado en: {KODI_ADDONS_PATH}"
            )
            return

        addons = get_installed_addons()

        if not addons:
            self.status_label.setText("No se encontraron addons de vídeo instalados.")
            return

        for addon in addons:
            item = QListWidgetItem(addon["name"])
            item.setData(Qt.UserRole, addon)
            if addon.get("error"):
                item.setForeground(QColor("#ff6b6b"))
                item.setToolTip(f"Error al leer addon.xml: {addon['error']}")
            else:
                tip = f"ID: {addon['id']}\nVersión: {addon['version']}"
                if addon.get("provides"):
                    tip += f"\nProvee: {addon['provides']}"
                item.setToolTip(tip)
            self.addon_list.addItem(item)

        self.status_label.setText(f"{len(addons)} addon(s) encontrado(s) — selecciona uno para ver canales")

    # ── Carga de canales ──────────────────────────────────────────────────────

    def _on_addon_clicked(self, item: QListWidgetItem):
        addon = item.data(Qt.UserRole)
        if not addon:
            return

        if addon.get("error"):
            QMessageBox.warning(
                self, "Addon con error",
                f"El addon '{addon['name']}' tiene errores en addon.xml:\n{addon['error']}"
            )
            return

        self._current_addon = addon
        self.channel_list.clear()
        self._all_channels = []
        self.search_box.clear()
        self.count_label.setText("")
        self.status_label.setText(f"Cargando canales de {addon['name']}…")
        self.progress_bar.show()

        if self._loader and self._loader.isRunning():
            self._loader.quit()
            self._loader.wait(500)

        self._loader = _ChannelLoader(addon, self)
        self._loader.channels_loaded.connect(self._on_channels_loaded)
        self._loader.load_error.connect(self._on_load_error)
        self._loader.start()

    def _on_channels_loaded(self, channels: List[Dict]):
        self.progress_bar.hide()
        self._all_channels = channels
        self._display_channels(channels)
        name = self._current_addon["name"] if self._current_addon else "addon"
        total = len([c for c in channels if c.get("type") not in ("info", "error")])
        self.status_label.setText(f"{total} canal(es) en {name}")
        self.count_label.setText(str(total))

    def _on_load_error(self, error: str):
        self.progress_bar.hide()
        self.status_label.setText(f"Error: {error}")
        QMessageBox.warning(self, "Error Kodi", f"No se pudieron cargar los canales:\n\n{error}")

    # ── Display ───────────────────────────────────────────────────────────────

    def _display_channels(self, channels: List[Dict]):
        self.channel_list.clear()
        for ch in channels:
            name = ch.get("name", "")
            ch_type = ch.get("type", "")
            url = ch.get("url", "")

            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, ch)

            if ch_type == "error":
                item.setForeground(QColor("#ff6b6b"))
            elif ch_type == "info":
                item.setForeground(QColor("#777777"))
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            elif ch_type == "acestream":
                item.setForeground(QColor("#4fc3f7"))
            elif not url:
                item.setForeground(QColor("#777777"))

            tooltip = url or "(sin URL)"
            if ch.get("group"):
                tooltip = f"[{ch['group']}]\n{tooltip}"
            item.setToolTip(tooltip)

            self.channel_list.addItem(item)

    def _filter_channels(self, text: str):
        text_lower = text.lower()
        if not text_lower:
            self._display_channels(self._all_channels)
            total = len([c for c in self._all_channels if c.get("type") not in ("info", "error")])
            self.count_label.setText(str(total))
            return
        filtered = [
            c for c in self._all_channels
            if text_lower in c.get("name", "").lower()
            or text_lower in c.get("group", "").lower()
        ]
        self._display_channels(filtered)
        total_all = len([c for c in self._all_channels if c.get("type") not in ("info", "error")])
        self.count_label.setText(f"{len(filtered)}/{total_all}")

    # ── Reproducción ──────────────────────────────────────────────────────────

    def _on_channel_double_clicked(self, item: QListWidgetItem):
        self._play_item(item)

    def _play_selected(self):
        selected = self.channel_list.selectedItems()
        if selected:
            self._play_item(selected[0])
        else:
            self.status_label.setText("Selecciona un canal primero.")

    def _play_item(self, item: QListWidgetItem):
        if not item:
            return
        ch = item.data(Qt.UserRole)
        if not ch:
            return
        url = ch.get("url", "")
        if not url:
            self.status_label.setText("Este canal no tiene URL de reproducción.")
            return
        self.status_label.setText(f"▶  {ch.get('name', url)}")
        self.play_url.emit(url)
