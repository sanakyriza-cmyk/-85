"""Расписание уроков МАОУ «СОШ № 85» (Екатеринбург) — приложение Kivy для Android.

На странице школа85.екатеринбург.рф/?section_id=13 расписание лежит не текстом,
а ссылками на файлы Google Drive (по одному на каждый день недели + общее).
Приложение находит эти ссылки, получает картинку-превью файла и показывает её.
Если превью получить не удалось — кнопка «Открыть в Drive» откроет сам файл.
"""
import io
import re
import threading
import webbrowser
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urljoin

import requests
from kivy.app import App
from kivy.clock import Clock
from kivy.core.image import Image as CoreImage
from kivy.metrics import dp, sp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.togglebutton import ToggleButton

# адрес школа85.екатеринбург.рф в punycode — так надёжнее работает на Android
PAGE_URL = "https://xn--85-6kc3bfr2e.xn--80acgfbsl1azdqr.xn--p1ai/?section_id=13"
HEADERS = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"}

# пункты меню: (подпись на кнопке, фрагмент текста ссылки на сайте)
MENU = [("Пн", "расписание на понедельник"), ("Вт", "расписание на вторник"),
        ("Ср", "расписание на сред"), ("Чт", "расписание на четверг"),
        ("Пт", "расписание на пятниц"), ("Общее", "расписание уроков")]


class LinkParser(HTMLParser):
    """Собирает все ссылки <a> вместе с их текстом."""

    def __init__(self):
        super().__init__()
        self.links = []  # [(href, текст)]
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def find_links():
    """Читает страницу расписания и возвращает {номер пункта меню: ссылка на файл}."""
    resp = requests.get(PAGE_URL, headers=HEADERS, timeout=25)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    parser = LinkParser()
    parser.feed(resp.text)
    found = {}
    for href, text in parser.links:
        text = text.lower()
        for i, (_, phrase) in enumerate(MENU):
            if phrase in text:
                found.setdefault(i, urljoin(PAGE_URL, href))
    return found


def fetch_image(url):
    """Возвращает байты картинки (превью файла Google Drive или саму картинку) либо None."""
    match = re.search(r"drive\.google\.com/file/d/([\w-]+)", url)
    if match:
        file_id = match.group(1)
        candidates = [f"https://drive.google.com/thumbnail?id={file_id}&sz=w2000",
                      f"https://drive.google.com/uc?export=download&id={file_id}"]
    else:
        candidates = [url]
    for candidate in candidates:
        try:
            with requests.get(candidate, headers=HEADERS, timeout=30, stream=True) as resp:
                if resp.ok and resp.headers.get("Content-Type", "").startswith("image/"):
                    return resp.content
        except requests.RequestException:
            pass
    return None


def open_url(url):
    """Открывает ссылку в браузере или приложении Google Drive."""
    try:
        from jnius import autoclass  # есть только на Android
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        activity.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    except Exception:
        webbrowser.open(url)


class ScheduleApp(App):
    title = "Расписание СОШ № 85"

    def build(self):
        self.links = {}    # номер пункта меню -> ссылка на файл
        self.current = 0   # выбранный пункт меню
        self.scale = 1.0   # масштаб картинки

        root = BoxLayout(orientation="vertical")

        # верхнее меню: дни недели + общее расписание
        menu = BoxLayout(size_hint_y=None, height=dp(52))
        self.tabs = []
        for i, (label, _) in enumerate(MENU):
            tab = ToggleButton(text=label, group="menu", allow_no_selection=False)
            tab.bind(on_release=lambda _w, i=i: self.show(i))
            menu.add_widget(tab)
            self.tabs.append(tab)
        root.add_widget(menu)

        # строка состояния (скрыта, пока в ней нет текста)
        self.status = Label(size_hint_y=None, height=0, font_size=sp(14),
                            halign="center", valign="middle")
        self.status.bind(width=lambda w, v: setattr(w, "text_size", (v, None)))
        root.add_widget(self.status)

        # картинка с расписанием: двигается пальцем по обеим осям
        self.scroll = ScrollView(do_scroll_x=True, do_scroll_y=True)
        self.picture = Image(size_hint=(None, None), size=(1, 1))
        self.scroll.add_widget(self.picture)
        self.scroll.bind(width=lambda *_: self.fit_picture())
        root.add_widget(self.scroll)

        # нижняя панель кнопок
        bar = BoxLayout(size_hint_y=None, height=dp(48))
        for text, action in (("-", lambda *_: self.zoom(-0.5)),
                             ("+", lambda *_: self.zoom(0.5)),
                             ("Обновить", lambda *_: self.refresh()),
                             ("Открыть в Drive", lambda *_: self.open_original())):
            bar.add_widget(Button(text=text, on_release=action))
        root.add_widget(bar)
        return root

    def on_start(self):
        weekday = date.today().weekday()           # 0 = понедельник
        self.show(weekday if weekday < 5 else 0)   # в выходные — понедельник

    def say(self, text):
        self.status.text = text
        self.status.height = dp(44) if text else 0

    def show(self, i):
        self.current = i
        self.tabs[i].state = "down"
        self.scale = 1.0
        self.picture.texture = None
        self.fit_picture()
        self.say("Загрузка…")
        threading.Thread(target=self.worker, args=(i,), daemon=True).start()

    def worker(self, i):
        """Работает в фоновом потоке, чтобы не вешать интерфейс."""
        data, message = None, ""
        try:
            if i not in self.links:
                self.links = find_links()
            url = self.links.get(i)
            if url is None:
                message = "На странице расписания нет ссылки для этого пункта"
            else:
                data = fetch_image(url)
                if data is None:
                    message = "Превью не загрузилось — нажмите «Открыть в Drive»"
        except Exception:
            message = "Не удалось связаться с сайтом школы"
        Clock.schedule_once(lambda _dt: self.finish(i, data, message))

    def finish(self, i, data, message):
        if i != self.current:  # пока грузилось, выбрали другой пункт
            return
        self.say(message)
        if data:
            try:
                ext = "png" if data[:4] == b"\x89PNG" else "jpg"
                self.picture.texture = CoreImage(io.BytesIO(data), ext=ext).texture
            except Exception:
                self.say("Не удалось показать файл — нажмите «Открыть в Drive»")
        self.fit_picture()

    def fit_picture(self):
        texture = self.picture.texture
        if texture is None:
            self.picture.size = (1, 1)
            return
        # шире оригинала растягивать нет смысла — будет только размыто
        width = min(self.scroll.width * self.scale, max(texture.width, self.scroll.width))
        self.picture.size = (width, width * texture.height / texture.width)

    def zoom(self, step):
        self.scale = min(4.0, max(1.0, self.scale + step))
        self.fit_picture()

    def refresh(self):
        self.links = {}
        self.show(self.current)

    def open_original(self):
        url = self.links.get(self.current)
        if url:
            open_url(url)


if __name__ == "__main__":
    ScheduleApp().run()
