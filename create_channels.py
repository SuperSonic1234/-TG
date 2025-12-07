#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
GUI-программа "Регер каналов" (tkinter + Telethon)

Функции:
1) Создать N каналов (публичные/приватные)
2) Назначить админа (если вступил)
3) Передать владельца (нужен 2FA)

UI:
- СВЕТЛАЯ нежная тема (пастель)
- Кнопка "Очистить лог"
- Выбор типа канала через Radiobutton
- Лог справа большой (PanedWindow)
- Левая часть компактная (кнопки помещаются)

Последняя доработка:
- Понятная обработка лимита на публичные каналы (русский WARN без дублей).
"""

import asyncio
import os
import random
import string
import threading
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

from telethon import TelegramClient, functions, types
from telethon.password import compute_check
from telethon.errors import (
    UsernameOccupiedError,
    SessionPasswordNeededError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    FloodWaitError,
)

CREATED_CHANNELS_LOG = "created_channels.txt"
SESSION_NAME = "tg_create_channels_session"


# -------------------- Telegram helpers --------------------

def log_created_channel(channel_id: int, title: str) -> None:
    with open(CREATED_CHANNELS_LOG, "a", encoding="utf-8") as f:
        f.write(f"{channel_id}\t{title}\n")


def load_created_channels_log() -> list[int]:
    if not os.path.exists(CREATED_CHANNELS_LOG):
        return []
    ids = []
    with open(CREATED_CHANNELS_LOG, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            cid = line.split("\t")[0]
            try:
                ids.append(int(cid))
            except ValueError:
                pass
    return ids


def gen_username(prefix: str) -> str:
    suffix = ''.join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return f"{prefix}_{suffix}"


async def make_channel_public(client: TelegramClient, channel, prefix: str, log_fn=None) -> str | None:
    """Ставит публичный username. Используем InputChannel."""
    try:
        input_channel = await client.get_input_entity(channel)
    except Exception as e:
        if log_fn:
            log_fn(f"[WARN] Ошибка получения InputChannel: {e}")
        return None

    for attempt in range(1, 6):
        username = gen_username(prefix)
        try:
            await client(functions.channels.UpdateUsernameRequest(
                channel=input_channel,
                username=username
            ))
            return username

        except UsernameOccupiedError:
            if log_fn:
                log_fn(f"[WARN] Username занят: {username} (попытка {attempt}/5)")
            continue

        except FloodWaitError as e:
            if log_fn:
                log_fn(f"[WARN] Лимит Telegram (FloodWait) при установке username: {e}")
            return None

        except Exception as e:
            msg = str(e).lower()
            if "admin of too many public channels" in msg:
                if log_fn:
                    log_fn("[WARN] Лимит Telegram: на аккаунте слишком много публичных каналов.")
                    log_fn("[WARN] Новый username не выдан. Канал останется приватным.")
                return None

            if log_fn:
                log_fn(f"[WARN] Не удалось назначить username '{username}': {e}")
            return None

    if log_fn:
        log_fn("[WARN] Не удалось подобрать свободный username за 5 попыток.")
    return None


async def export_invite_link(client: TelegramClient, channel) -> str | None:
    try:
        invite = await client(functions.messages.ExportChatInviteRequest(
            peer=channel,
            legacy_revoke_permanent=False,
            request_needed=False,
            expire_date=None,
            usage_limit=None,
            title="auto-invite"
        ))
        return invite.link
    except Exception:
        return None


async def create_one_channel(client, title, about, public, prefix, log_fn=None):
    result = await client(
        functions.channels.CreateChannelRequest(
            title=title,
            about=about,
            broadcast=True,
            megagroup=False,
        )
    )
    channel = result.chats[0]
    log_created_channel(channel.id, channel.title)

    pub_link = None
    if public:
        username = await make_channel_public(client, channel, prefix, log_fn=log_fn)
        if username:
            pub_link = f"https://t.me/{username}"

    invite_link = await export_invite_link(client, channel)
    return channel, pub_link, invite_link


async def is_user_in_channel(client, channel, username_or_id: str) -> bool:
    if not username_or_id:
        return False
    user = await client.get_entity(username_or_id)
    try:
        await client(functions.channels.GetParticipantRequest(channel=channel, participant=user))
        return True
    except Exception:
        return False


async def grant_admin_to_user(client, channel, username_or_id: str):
    entity = await client.get_entity(username_or_id)

    desired_rights = dict(
        change_info=True,
        post_messages=True,
        edit_messages=True,
        delete_messages=True,
        ban_users=True,
        invite_users=True,
        pin_messages=True,
        add_admins=True,
        anonymous=False,
        manage_call=True,
        manage_video_chats=True,
    )

    valid_fields = set(types.ChatAdminRights().to_dict().keys())
    filtered = {k: v for k, v in desired_rights.items() if k in valid_fields}
    rights = types.ChatAdminRights(**filtered)

    await client(
        functions.channels.EditAdminRequest(
            channel=channel,
            user_id=entity,
            admin_rights=rights,
            rank="Admin",
        )
    )


async def transfer_ownership(client, channel, new_owner: str, twofa_password: str):
    pwd = await client(functions.account.GetPasswordRequest())
    if not pwd.has_password:
        raise RuntimeError("На аккаунте не включена 2FA")

    check = compute_check(pwd, twofa_password)
    new_creator = await client.get_entity(new_owner)

    await client(
        functions.channels.EditCreatorRequest(
            channel=channel,
            user_id=new_creator,
            password=check
        )
    )


# -------------------- GUI app --------------------

class ReggerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Авто Создание каналов TG")

        self.geometry("980x690")
        self.minsize(940, 650)

        self._build_styles()
        self._build_ui()
        self._enable_clipboard_shortcuts()

    def _build_styles(self):
        # ---- light gentle palette ----
        self.L_BG = "#B9B8B8"        # общий фон
        self.L_PANEL = "#C0C0C0"    # панели / блоки
        self.L_PANEL_2 = "#BEBEBE"  # вторичные
        self.L_TEXT = "#1B2330"     # основной текст
        self.L_MUTED = "#6B778C"    # вторичный текст
        self.L_ACCENT = "#656566"   # мягкий акцент (лавандово-синий)
        self.L_ACCENT_HOVER = "#6B8CFA"
        self.L_ENTRY = "#E3E6E6"    # фон полей
        self.L_ENTRY_FG = "#111827" # текст полей
        self.L_BORDER = "#121213"   # рамки

        self.configure(bg=self.L_BG)

        style = ttk.Style(self)
        style.theme_use("clam")

        # базовый стиль
        style.configure(".",
                        background=self.L_BG,
                        foreground=self.L_TEXT,
                        fieldbackground=self.L_ENTRY,
                        bordercolor=self.L_BORDER)

        # заголовок
        style.configure("Title.TLabel",
                        font=("Segoe UI", 18, "bold"),
                        foreground="#ffffff",
                        background=self.L_ACCENT,
                        padding=8)

        # рамки секций
        style.configure("Section.TLabelframe",
                        background=self.L_PANEL,
                        foreground=self.L_TEXT,
                        padding=6,
                        bordercolor=self.L_BORDER,
                        lightcolor=self.L_BORDER,
                        darkcolor=self.L_BORDER)

        style.configure("Section.TLabelframe.Label",
                        background=self.L_PANEL,
                        foreground=self.L_TEXT,
                        font=("Segoe UI", 9, "bold"))

        style.configure("TFrame", background=self.L_BG)
        style.configure("TLabelframe", background=self.L_PANEL)
        style.configure("TLabel", background=self.L_PANEL, foreground=self.L_TEXT)

        style.configure("TRadiobutton",
                        background=self.L_PANEL,
                        foreground=self.L_TEXT)

        style.configure("TEntry",
                        fieldbackground=self.L_ENTRY,
                        foreground=self.L_ENTRY_FG,
                        insertcolor=self.L_ENTRY_FG)

        # кнопки — мягкие
        style.configure("Accent.TButton",
                        font=("Segoe UI", 9, "bold"),
                        padding=5,
                        background=self.L_ACCENT,
                        foreground="#ffffff",
                        bordercolor=self.L_ACCENT)

        style.map("Accent.TButton",
                  background=[("active", self.L_ACCENT_HOVER)],
                  foreground=[("active", "#ffffff")])

        style.configure("Ghost.TButton",
                        font=("Segoe UI", 9, "bold"),
                        padding=4,
                        background=self.L_PANEL_2,
                        foreground=self.L_TEXT,
                        bordercolor=self.L_BORDER)

        style.map("Ghost.TButton",
                  background=[("active", "#E2E7F3")])

    def _build_ui(self):
        title_bar = ttk.Label(self, text="Авто Создание каналов TG", style="Title.TLabel", anchor="center")
        title_bar.pack(fill="x")

        paned = ttk.Panedwindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill="both", expand=True, padx=8, pady=8)

        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=2)
        paned.add(right, weight=3)

        # ---------------- LEFT ----------------
        container = ttk.Frame(left, padding=4)
        container.pack(fill="both", expand=True)

        acc = ttk.Labelframe(container, text="Данные аккаунта Telegram", style="Section.TLabelframe")
        acc.pack(fill="x")

        self.api_id_var = tk.StringVar()
        self.api_hash_var = tk.StringVar()
        self.phone_var = tk.StringVar()
        self.twofa_var = tk.StringVar()

        self._row(acc, "API_ID:", self.api_id_var)
        self._row(acc, "API_HASH:", self.api_hash_var)
        self._row(acc, "Телефон (+7...):", self.phone_var)
        self._row(acc, "2FA пароль:", self.twofa_var, show="*")

        params = ttk.Labelframe(container, text="Параметры создания", style="Section.TLabelframe")
        params.pack(fill="x", pady=(6, 0))

        self.count_var = tk.StringVar(value="1")
        self.prefix_var = tk.StringVar(value="pub")
        self.title_tpl_var = tk.StringVar(value="Канал {i}")
        self.about_var = tk.StringVar(value="")
        self.delay_var = tk.StringVar(value="3")

        self.channel_type_var = tk.StringVar(value="public")

        privacy_box = ttk.Frame(params)
        privacy_box.grid(row=0, column=2, rowspan=3, padx=6, sticky="nw")

        ttk.Label(privacy_box, text="Тип канала:", foreground=self.L_MUTED)\
            .pack(anchor="w", pady=(0, 1))

        ttk.Radiobutton(
            privacy_box,
            text="Открытый",
            value="public",
            variable=self.channel_type_var
        ).pack(anchor="w")
        ttk.Radiobutton(
            privacy_box,
            text="Закрытый",
            value="private",
            variable=self.channel_type_var
        ).pack(anchor="w")

        self._row(params, "Кол-во каналов:", self.count_var)
        self._row(params, "Префикс @username:", self.prefix_var)
        self._row(params, "Шаблон названия:", self.title_tpl_var)
        self._row(params, "Описание:", self.about_var)
        self._row(params, "Задержка (сек):", self.delay_var)

        roles = ttk.Labelframe(container, text="Админ и передача владельца", style="Section.TLabelframe")
        roles.pack(fill="x", pady=(6, 0))

        self.admin_var = tk.StringVar()
        self.owner_var = tk.StringVar()

        self._row(roles, "Админ (username/ID):", self.admin_var)
        self._row(roles, "Новый владелец:", self.owner_var)

        # ---- Buttons ----
        btns = ttk.Frame(container)
        btns.pack(fill="x", pady=6)

        self.create_btn = ttk.Button(btns, text="1) Создать каналы", style="Accent.TButton",
                                     command=self.on_create)
        self.promote_btn = ttk.Button(btns, text="2) Назначить админа", style="Accent.TButton",
                                      command=self.on_promote)
        self.transfer_btn = ttk.Button(btns, text="3) Передать владельца", style="Accent.TButton",
                                       command=self.on_transfer)

        btns.columnconfigure(0, weight=1)
        btns.columnconfigure(1, weight=1)

        self.create_btn.grid(row=0, column=0, sticky="we", padx=2, pady=2)
        self.promote_btn.grid(row=0, column=1, sticky="we", padx=2, pady=2)
        self.transfer_btn.grid(row=1, column=0, columnspan=2, sticky="we", padx=2, pady=2)

        # ---------------- RIGHT (LOG) ----------------
        log_frame = ttk.Labelframe(right, text="Лог работы", style="Section.TLabelframe")
        log_frame.pack(fill="both", expand=True)

        top_log_bar = ttk.Frame(log_frame)
        top_log_bar.pack(fill="x", pady=(0, 6))

        clear_btn = ttk.Button(top_log_bar, text="Очистить лог",
                               style="Ghost.TButton", command=self.clear_log)
        clear_btn.pack(side="right")

        self.log = scrolledtext.ScrolledText(
            log_frame,
            font=("Consolas", 10),
            bg="#FFFFFF",
            fg=self.L_TEXT,
            insertbackground=self.L_TEXT
        )
        self.log.pack(fill="both", expand=True)

        self._log_line("Заполни данные слева и нажми «Создать каналы».")

    def clear_log(self):
        self.log.delete("1.0", "end")
        self._log_line("Лог очищен.")

    def _row(self, parent, label, var, show=None):
        r = parent.grid_size()[1]
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", pady=2)
        ent = ttk.Entry(parent, textvariable=var, width=36, show=show)
        ent.grid(row=r, column=1, sticky="we", pady=2, padx=5)
        parent.columnconfigure(1, weight=1)

    def _log_line(self, text: str):
        self.log.insert("end", text + "\n")
        self.log.see("end")

    def _disable_buttons(self):
        self.create_btn.config(state="disabled")
        self.promote_btn.config(state="disabled")
        self.transfer_btn.config(state="disabled")

    def _enable_buttons(self):
        self.create_btn.config(state="normal")
        self.promote_btn.config(state="normal")
        self.transfer_btn.config(state="normal")

    # ---------- Clipboard ----------
    def _enable_clipboard_shortcuts(self):
        def paste_event(widget):
            try:
                text = self.clipboard_get()
            except Exception:
                return "break"
            cls = widget.winfo_class()
            if cls == "Text":
                widget.insert("insert", text)
            else:
                widget.insert(widget.index("insert"), text)
            return "break"

        def copy_event(widget):
            try:
                cls = widget.winfo_class()
                if cls == "Text":
                    text = widget.get("sel.first", "sel.last")
                else:
                    text = widget.selection_get()
                self.clipboard_clear()
                self.clipboard_append(text)
            except Exception:
                pass
            return "break"

        RU_V = "\u043c"  # м
        RU_C = "\u0441"  # с

        def bind_widget(w):
            def on_ctrl_keypress(e):
                if (e.state & 0x4) == 0x4:
                    ks = (e.keysym or "").lower()
                    ch = (e.char or "").lower()
                    if ks == "v" or ch in ("v", RU_V):
                        return paste_event(w)
                    if ks == "c" or ch in ("c", RU_C):
                        return copy_event(w)
                return None

            w.bind("<Control-KeyPress>", on_ctrl_keypress, add=True)
            w.bind("<Shift-Insert>", lambda e: paste_event(w), add=True)
            w.bind("<Control-Insert>", lambda e: copy_event(w), add=True)

        def walk(parent):
            for child in parent.winfo_children():
                cls = child.winfo_class()
                if cls in ("TEntry", "Entry", "Text"):
                    bind_widget(child)
                walk(child)
        walk(self)

    # ---------- Modal dialogs for auth ----------
    def _ask_modal(self, title: str, label: str, secret=False) -> str | None:
        result = {"value": None}
        ev = threading.Event()

        def show():
            win = tk.Toplevel(self)
            win.title(title)
            win.resizable(False, False)
            win.grab_set()
            win.focus_force()
            win.configure(bg=self.L_PANEL)

            ttk.Label(win, text=label, padding=10).pack()
            var = tk.StringVar()
            ent = ttk.Entry(win, textvariable=var, width=30, show="*" if secret else "")
            ent.pack(padx=10, pady=6)
            ent.focus_set()

            btns = ttk.Frame(win)
            btns.pack(pady=10)

            def ok():
                result["value"] = var.get().strip()
                win.destroy()
                ev.set()

            def cancel():
                result["value"] = None
                win.destroy()
                ev.set()

            ttk.Button(btns, text="OK", command=ok).pack(side="left", padx=5)
            ttk.Button(btns, text="Отмена", command=cancel).pack(side="left", padx=5)
            win.protocol("WM_DELETE_WINDOW", cancel)

        self.after(0, show)
        ev.wait()
        return result["value"]

    def ask_code(self) -> str | None:
        return self._ask_modal("Код из Telegram", "Введите код, который пришёл в Telegram:")

    def ask_twofa(self) -> str | None:
        return self._ask_modal("Пароль 2FA", "Введите пароль 2FA:", secret=True)

    # ---------- Telethon auth ----------
    async def ensure_authorized(self, client: TelegramClient, phone: str, log_fn):
        await client.connect()
        if await client.is_user_authorized():
            return True

        log_fn("[INFO] Сессии нет. Отправляю код...")
        try:
            await client.send_code_request(phone)
        except PhoneNumberInvalidError:
            log_fn("[ERR] Неверный номер телефона.")
            return False
        except FloodWaitError as e:
            log_fn(f"[ERR] Лимит Telegram (FloodWait) при отправке кода: {e}")
            return False

        code = self.ask_code()
        if not code:
            log_fn("[ERR] Ввод кода отменён.")
            return False

        try:
            await client.sign_in(phone=phone, code=code)
            log_fn("[OK] Вход выполнен.")
            return True
        except PhoneCodeInvalidError:
            log_fn("[ERR] Неверный код.")
            return False
        except SessionPasswordNeededError:
            log_fn("[INFO] Требуется пароль 2FA.")
            pwd = self.twofa_var.get().strip() or self.ask_twofa()
            if not pwd:
                log_fn("[ERR] Ввод 2FA отменён.")
                return False
            await client.sign_in(password=pwd)
            log_fn("[OK] Вход выполнен с 2FA.")
            return True
        except Exception as e:
            log_fn(f"[ERR] Ошибка входа: {e}")
            return False

    def _validate_account(self):
        try:
            api_id = int(self.api_id_var.get().strip())
        except ValueError:
            messagebox.showerror("Ошибка", "API_ID должен быть числом.")
            return None

        api_hash = self.api_hash_var.get().strip()
        phone = self.phone_var.get().strip()

        if not api_hash:
            messagebox.showerror("Ошибка", "API_HASH обязателен.")
            return None
        if not phone:
            messagebox.showerror("Ошибка", "Телефон обязателен.")
            return None

        return api_id, api_hash, phone

    # ---------------- Button handlers ----------------

    def on_create(self):
        acc = self._validate_account()
        if not acc:
            return
        api_id, api_hash, phone = acc

        try:
            count = int(self.count_var.get().strip())
            delay = float(self.delay_var.get().strip())
        except ValueError:
            messagebox.showerror("Ошибка", "Количество и задержка должны быть числами.")
            return

        public = (self.channel_type_var.get() == "public")
        prefix = (self.prefix_var.get().strip() or "pub") if public else "pub"
        title_tpl = self.title_tpl_var.get().strip() or "Канал {i}"
        about = self.about_var.get().strip()

        self._disable_buttons()
        self._log_line("\n=== Создание каналов ===")

        def worker():
            asyncio.run(self._create_async(api_id, api_hash, phone, count, public, prefix, title_tpl, about, delay))
        threading.Thread(target=worker, daemon=True).start()

    async def _create_async(self, api_id, api_hash, phone, count, public, prefix, title_tpl, about, delay):
        log_fn = lambda msg: self.after(0, self._log_line, msg)
        client = TelegramClient(SESSION_NAME, api_id, api_hash)
        created = []

        try:
            ok = await self.ensure_authorized(client, phone, log_fn)
            if not ok:
                return

            for i in range(1, count + 1):
                title = title_tpl.format(i=i)
                try:
                    ch, pub_link, inv_link = await create_one_channel(
                        client, title, about, public, prefix, log_fn=log_fn
                    )
                    created.append((ch.id, ch.title, pub_link, inv_link))
                    log_fn(f"[OK] {i}/{count} «{ch.title}» id={ch.id}")
                    if pub_link:
                        log_fn(f"     публичный: {pub_link}")
                    if inv_link:
                        log_fn(f"     инвайт:    {inv_link}")

                except FloodWaitError as e:
                    log_fn(f"[ERR] Лимит Telegram (FloodWait) при создании канала: {e}")
                    break
                except Exception as e:
                    log_fn(f"[ERR] Не удалось создать «{title}»: {e}")
                    break

                if i < count and delay > 0:
                    await asyncio.sleep(delay)

        finally:
            log_fn("\n=== Список созданных каналов ===")
            for cid, t, pub_link, inv_link in created:
                log_fn(f"- {t} (id={cid})")
                if pub_link:
                    log_fn(f"   {pub_link}")
                if inv_link:
                    log_fn(f"   {inv_link}")

            log_fn("Создание завершено. Админ должен вступить в каналы перед назначением.")
            self.after(0, self._enable_buttons)
            await client.disconnect()

    def on_promote(self):
        acc = self._validate_account()
        if not acc:
            return
        api_id, api_hash, phone = acc

        admin_user = self.admin_var.get().strip()
        if not admin_user:
            messagebox.showwarning("Внимание", "Админ не указан.")
            return

        self._disable_buttons()
        self._log_line("\n=== Назначение админа ===")

        def worker():
            asyncio.run(self._promote_async(api_id, api_hash, phone, admin_user))
        threading.Thread(target=worker, daemon=True).start()

    async def _promote_async(self, api_id, api_hash, phone, admin_user):
        log_fn = lambda msg: self.after(0, self._log_line, msg)
        ids = load_created_channels_log()
        if not ids:
            log_fn("[ERR] Лог пуст, назначать админа нечего.")
            self.after(0, self._enable_buttons)
            return

        client = TelegramClient(SESSION_NAME, api_id, api_hash)
        try:
            ok = await self.ensure_authorized(client, phone, log_fn)
            if not ok:
                return

            for idx, cid in enumerate(ids, start=1):
                try:
                    channel = await client.get_entity(cid)
                    joined = await is_user_in_channel(client, channel, admin_user)
                    if not joined:
                        log_fn(f"[SKIP] {idx}/{len(ids)} «{channel.title}»: админ ещё не вступил")
                        continue

                    await grant_admin_to_user(client, channel, admin_user)
                    log_fn(f"[OK] {idx}/{len(ids)} «{channel.title}»: админ назначен")

                except Exception as e:
                    log_fn(f"[WARN] {idx}/{len(ids)} cid={cid}: {e}")

        finally:
            log_fn("Назначение админов завершено.")
            self.after(0, self._enable_buttons)
            await client.disconnect()

    def on_transfer(self):
        acc = self._validate_account()
        if not acc:
            return
        api_id, api_hash, phone = acc

        new_owner = self.owner_var.get().strip()
        twofa = self.twofa_var.get().strip()

        if not new_owner:
            messagebox.showwarning("Внимание", "Новый владелец не указан.")
            return
        if not twofa:
            messagebox.showwarning("Внимание", "2FA пароль не указан.")
            return

        self._disable_buttons()
        self._log_line("\n=== Передача владельца ===")

        def worker():
            asyncio.run(self._transfer_async(api_id, api_hash, phone, new_owner, twofa))
        threading.Thread(target=worker, daemon=True).start()

    async def _transfer_async(self, api_id, api_hash, phone, new_owner, twofa):
        log_fn = lambda msg: self.after(0, self._log_line, msg)
        ids = load_created_channels_log()
        if not ids:
            log_fn("[ERR] Лог пуст, передавать владельца нечего.")
            self.after(0, self._enable_buttons)
            return

        client = TelegramClient(SESSION_NAME, api_id, api_hash)
        try:
            ok = await self.ensure_authorized(client, phone, log_fn)
            if not ok:
                return

            for idx, cid in enumerate(ids, start=1):
                try:
                    channel = await client.get_entity(cid)
                    await transfer_ownership(client, channel, new_owner, twofa)
                    log_fn(f"[OK] {idx}/{len(ids)} «{channel.title}»: владелец передан")
                except Exception as e:
                    log_fn(f"[WARN] {idx}/{len(ids)} cid={cid}: {e}")

        finally:
            log_fn("Передача владельца завершена. Если были WARN по cooldown — повтори позже.")
            self.after(0, self._enable_buttons)
            await client.disconnect()


if __name__ == "__main__":
    app = ReggerApp()
    app.mainloop()
