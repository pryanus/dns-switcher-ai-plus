"""Строка сервиса: состояние, текущий маршрут и подбор по кнопке."""
from pathlib import Path
from PySide6.QtGui import QIcon
from PySide6.QtCore import QSize
from typing import Optional, Dict, List
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QToolButton, QLineEdit, QSizePolicy
from core.verifier import ServiceStatus
from core.validation import public_ip, domain_name
from core.service_checks import account_note
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl


class ServiceCard(QWidget):
    check_requested = Signal(str)
    apply_ip_requested = Signal(str, str, str)
    favorite_toggled = Signal(str, bool)
    hide_requested = Signal(str)
    route_feedback = Signal(str, str)
    domains_added = Signal(str, list)

    def __init__(self, service, current_ip=None, route_info=None, parent=None):
        super().__init__(parent)
        self.service, self.current_ip = service, current_ip
        self.route_info = route_info or {}
        self._has_fresh_result = False
        self._result_applied = False
        self.is_expanded = False
        self.candidates = []
        self.setObjectName('serviceCard')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(16, 12, 16, 12)
        self.main_layout.setSpacing(8)

        top = QHBoxLayout()
        self.name_label = QLabel(service.name)
        self.name_label.setWordWrap(True)
        self.name_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.name_label.setStyleSheet('font-size: 19px; font-weight: 600;')
        top.addWidget(self.name_label, 1)
        top.addStretch()
        self.status_badge = QLabel()
        top.addWidget(self.status_badge)
        self.fav_btn = QToolButton()
        self.fav_btn.setCheckable(True)
        self.fav_btn.setIconSize(QSize(22, 22))
        self.fav_btn.setFixedSize(44, 44)
        self.fav_btn.setChecked(service.is_favorite)
        self.fav_btn.setAccessibleName('Добавить в избранное')
        self.fav_btn.setToolTip('Добавить или убрать из избранного')
        self.fav_btn.clicked.connect(self._on_fav_clicked)
        self.quick_hide_btn = QToolButton()
        self.quick_hide_btn.setText('Скрыть')
        self.quick_hide_btn.setToolTip('Убрать сервис из каталога (вернуть можно в меню скрытых)')
        self.quick_hide_btn.setStyleSheet('QToolButton { font-size: 13px; color: #8e8e98; padding: 4px 8px; border: none; background: transparent; } QToolButton:hover { color: #d0d0d8; }')
        self.quick_hide_btn.clicked.connect(lambda: self.hide_requested.emit(service.id))
        top.addWidget(self.quick_hide_btn)
        top.addWidget(self.fav_btn)
        self.main_layout.addLayout(top)

        bottom = QHBoxLayout()
        info = QVBoxLayout()
        info.setSpacing(3)
        self.cat_label = QLabel(service.primary_domain)
        self.cat_label.setStyleSheet('font-size: 14px; color: #aaaab2;')
        self.ip_badge = QLabel()
        self.ip_badge.setWordWrap(True)
        self.ip_badge.setStyleSheet('font-size: 14px; color: #aaaab2;')
        info.addWidget(self.cat_label)
        info.addWidget(self.ip_badge)
        bottom.addLayout(info, 1)
        self.action_btn = QPushButton('Подобрать')
        self.action_btn.setProperty('class', 'primaryBtn')
        self.action_btn.setToolTip('Подобрать маршрут с проверкой входа, API и файлов')
        self.action_btn.clicked.connect(lambda: self.check_requested.emit(service.id))
        bottom.addWidget(self.action_btn)
        self.expand_btn = QToolButton()
        self.expand_btn.setText('Подробнее')
        self.expand_btn.clicked.connect(self.toggle_expanded)
        bottom.addWidget(self.expand_btn)
        self.main_layout.addLayout(bottom)

        self.help_label = QLabel()
        self.help_label.setWordWrap(True)
        self.help_label.setStyleSheet('font-size: 14px; color: #aaaab2;')
        self.main_layout.addWidget(self.help_label)
        self.feedback_row = QWidget()
        feedback_layout = QHBoxLayout(self.feedback_row)
        feedback_layout.setContentsMargins(0, 0, 0, 0)
        open_btn = QPushButton('Открыть')
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl('https://' + service.primary_domain)))
        self.next_btn = QPushButton('Другой маршрут')
        self.next_btn.clicked.connect(lambda: self.route_feedback.emit(service.id, 'reject'))
        self.restore_dns_btn = QPushButton('Сбросить DNS')
        self.restore_dns_btn.setToolTip('Удалить только записи DNS Switcher для этого сервиса. Исходные строки hosts сохраняются.')
        self.restore_dns_btn.clicked.connect(lambda: self.route_feedback.emit(service.id, 'restore_dns'))
        for button in (open_btn, self.next_btn, self.restore_dns_btn):
            feedback_layout.addWidget(button)
        self.main_layout.addWidget(self.feedback_row)

        self.detail_widget = QWidget()
        self.detail_layout = QVBoxLayout(self.detail_widget)
        self.detail_layout.setContentsMargins(0, 8, 0, 0)
        self.detail_layout.setSpacing(12)
        self.domains_label = QLabel('Домены: ' + ', '.join(service.domains))
        self.domains_label.setWordWrap(True)
        self.domains_label.setStyleSheet('font-size: 14px; color: #aaaab2;')
        self.detail_layout.addWidget(self.domains_label)
        add_domain_row = QHBoxLayout()
        self.extra_domain_input = QLineEdit()
        self.extra_domain_input.setPlaceholderText('Добавить свои домены (через запятую или пробел)')
        add_domain_row.addWidget(self.extra_domain_input)
        self.add_domain_btn = QPushButton('+ Домен')
        self.add_domain_btn.setToolTip('Добавить дополнительные домены в этот сервис')
        self.add_domain_btn.clicked.connect(self._on_add_domains)
        add_domain_row.addWidget(self.add_domain_btn)
        self.detail_layout.addLayout(add_domain_row)
        self.result_label = QLabel(self.route_info.get('details') or
            (service.description if service.routing_mode != 'geo' else account_note(service.id)))
        self.result_label.setWordWrap(True)
        self.result_label.setStyleSheet('font-size: 14px; color: #aaaab2;')
        self.detail_layout.addWidget(self.result_label)
        self.candidates_box = QVBoxLayout()
        self.detail_layout.addLayout(self.candidates_box)
        manual = QHBoxLayout()
        self.manual_ip_input = QLineEdit()
        self.manual_ip_input.setPlaceholderText('Публичный IP вручную')
        manual.addWidget(self.manual_ip_input)
        apply = QPushButton('Проверить и применить')
        apply.clicked.connect(self._on_apply_manual_ip)
        manual.addWidget(apply)
        self.detail_layout.addLayout(manual)
        controls = QHBoxLayout()
        hide_btn = QPushButton('Скрыть сервис')
        hide_btn.setToolTip('Убрать из каталога, избранного и автоматического подбора. Записи hosts сохраняются.')
        hide_btn.clicked.connect(lambda: self.hide_requested.emit(service.id))
        reset_btn = QPushButton('Начать пул сначала')
        reset_btn.setToolTip('Сбросить пропуски и начать подбор с GeoHide по приоритету провайдеров')
        reset_btn.clicked.connect(lambda: self.route_feedback.emit(service.id, 'reset'))
        controls.addWidget(hide_btn)
        controls.addWidget(reset_btn)
        self.detail_layout.addLayout(controls)
        self.detail_widget.hide()
        self.main_layout.addWidget(self.detail_widget)
        for button in self.findChildren(QPushButton) + self.findChildren(QToolButton):
            button.setCursor(Qt.PointingHandCursor)
        self._update_display()
        if service.routing_mode != 'geo':
            self.action_btn.setToolTip(service.description)
            self.next_btn.setEnabled(False)

    def _on_fav_clicked(self):
        self.service.is_favorite = self.fav_btn.isChecked()
        self._update_display()
        self.favorite_toggled.emit(self.service.id, self.service.is_favorite)

    def _on_apply_manual_ip(self):
        try:
            ip = public_ip(self.manual_ip_input.text())
        except ValueError:
            self.result_label.setText('Введите корректный публичный IPv4 или IPv6.')
            return
        self.apply_ip_requested.emit(self.service.id, ip, 'Вручную')

    def _on_add_domains(self):
        raw_items = self.extra_domain_input.text().replace(',', ' ').split()
        if not raw_items:
            return
        parsed = []
        for item in raw_items:
            cleaned = item.strip().lower()
            if cleaned.startswith(('http://', 'https://')):
                cleaned = cleaned.split('://', 1)[1].split('/', 1)[0]
            else:
                cleaned = cleaned.split('/', 1)[0]
            try:
                valid = domain_name(cleaned)
            except (ValueError, UnicodeError):
                self.result_label.setText(f'Некорректный домен: {item}')
                return
            if valid not in parsed:
                parsed.append(valid)
        if parsed:
            self.extra_domain_input.clear()
            self.domains_added.emit(self.service.id, parsed)

    def refresh_domains_label(self):
        self.domains_label.setText('Домены: ' + ', '.join(self.service.domains))

    def toggle_expanded(self):
        self.is_expanded = not self.is_expanded
        self.detail_widget.setVisible(self.is_expanded)
        self.expand_btn.setText('Свернуть' if self.is_expanded else
                               f'Подробнее ({len(self.candidates)})' if self.candidates else 'Подробнее')

    def set_current_ip(self, ip, route_info=None):
        self.current_ip = ip
        self.route_info = route_info or {}
        self._update_display()

    def set_verification_result(self, result, provider_name=''):
        self._has_fresh_result = True
        self._result_applied = getattr(result, 'applied', False)
        if getattr(result, 'applied', False):
            self.current_ip = result.ip
        current_provider = self.route_info.get('provider_name', '')
        if getattr(result, 'applied', False) or getattr(result, 'is_current', False):
            current_provider = provider_name
        self.route_info = dict(status=result.status.value, latency_ms=result.latency_ms,
                               details=result.details, provider_name=current_provider,
                               suggested=getattr(result, 'suggested', False),
                               route_message=getattr(result, 'route_message', ''),
                               outcome=getattr(result, 'outcome', ''),
                               confirmable=getattr(result, 'confirmable', True),
                               confirmed=getattr(result, 'confirmed', self.route_info.get('confirmed', False)))
        self.result_label.setText(result.details)
        self._update_display()

    def set_candidates(self, candidates):
        self.candidates = candidates
        if not self.is_expanded:
            self.expand_btn.setText(f'Подробнее ({len(candidates)})' if candidates else 'Подробнее')
        self._render_candidates()

    def _update_display(self):
        self.fav_btn.setText('')
        star_name = 'star-filled.svg' if self.service.is_favorite else 'star.svg'
        self.fav_btn.setIcon(QIcon(str(Path(__file__).resolve().parents[1] / 'assets' / star_name)))
        action = 'Убрать из избранного' if self.service.is_favorite else 'Добавить в избранное'
        self.fav_btn.setToolTip(action)
        self.fav_btn.setAccessibleName(action)
        self.fav_btn.setChecked(self.service.is_favorite)
        self.fav_btn.setStyleSheet('padding: 8px; border: none; background: transparent;')
        provider = self.route_info.get('provider_name', '')
        if provider == 'Прямое подключение' or self.route_info.get('direct'):
            self.ip_badge.setText('Прямое подключение · Системный DNS')
        else:
            self.ip_badge.setText(f"{provider or 'Из hosts'} · {self.current_ip}" if self.current_ip else 'Системный DNS')
        status = self.route_info.get('status', 'UNKNOWN')
        label, color = {'OK': ('Работает напрямую' if provider == 'Прямое подключение' else 'Маршрут отвечает', '#7acb9c'),
                        'PARTIAL': ('DNS применён' if self._result_applied else 'Проверка завершена', '#aaaab2'),
                        'DEAD': ('Не удалось проверить', '#aaaab2'),
                        'UNKNOWN': ('Не удалось проверить', '#aaaab2')}.get(status, ('', '#aaaab2'))
        if self.route_info.get('suggested'):
            label, color = 'Найден маршрут', '#79adff'
        if self.route_info.get('route_message') and (status != 'OK' or not self.route_info.get('confirmed')):
            label = self.route_info['route_message']
        self.feedback_row.setVisible(True)
        self.next_btn.setEnabled(self.service.routing_mode == 'geo')

        self.help_label.setText(self.route_info.get('outcome', ''))
        self.help_label.setVisible(bool(self.help_label.text()))
        self.status_badge.setText(label)
        self.status_badge.setVisible(self._has_fresh_result and bool(label))
        self.status_badge.setStyleSheet(f'font-size: 14px; color: {color};')
        self.status_badge.setToolTip('')

    def _render_candidates(self):
        while self.candidates_box.count():
            item = self.candidates_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for candidate in self.candidates:
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            state = 'Cloudflare: доступ не подтверждён' if candidate.get('browser_required') else candidate.get('category', candidate['status'])
            label = QLabel(f"{candidate['provider_name']} / {candidate.get('domain', self.service.primary_domain)} / {candidate['ip']} / {state} / {candidate.get('details', '')}")
            cache = candidate.get('cache_info', [])
            if cache:
                label.setText(label.text() + ' / ' + '; '.join(
                    x['provider'] + ': ' + ('кэш устарел или дата неизвестна' if x['stale'] else 'база ' + str(x['last_updated']))
                    for x in cache))
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            label.setStyleSheet('font-size: 14px;')
            layout.addWidget(label, 1)
            if (candidate['status'] == 'OK' or candidate.get('routable')) and candidate.get('domain', self.service.primary_domain) == self.service.primary_domain:
                button = QPushButton('Выбрать')
                sources = candidate.get('sources') or []
                primary_provider = sources[0]['name'] if sources and isinstance(sources[0], dict) and sources[0].get('name') else candidate['provider_name']
                button.clicked.connect(lambda checked=False, ip=candidate['ip'], pname=primary_provider:
                    self.apply_ip_requested.emit(self.service.id, ip, pname))
                layout.addWidget(button)
            self.candidates_box.addWidget(row)
