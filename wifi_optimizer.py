
import tkinter as tk
from tkinter import ttk, messagebox
import threading
import subprocess
import re
import socket
import ipaddress
import time
import queue
import webbrowser
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BG = "#0b1018"
PANEL = "#131c29"
FG = "#e8f0ff"
ACCENT = "#42a5ff"
GREEN = "#36d399"
RED = "#ff647c"
MUTED = "#8c9bb2"

KEYWORDS = [
    "wireless", "wifi", "wi-fi", "wlan",
    "status", "device", "client", "network",
    "radio", "dhcp", "internet", "connection",
    "advanced"
]


def command(cmd):
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            shell=True
        )
        return result.stdout
    except Exception:
        return ""


def get_gateway():
    output = command("ipconfig")

    match = re.search(
        r"Default Gateway[^\n]*:\s*(\d+\.\d+\.\d+\.\d+)",
        output,
        re.I
    )

    if match:
        return match.group(1)

    return ""


def ping(ip):
    try:
        result = subprocess.run(
            ["ping", "-n", "4", "-w", "1000", ip],
            capture_output=True,
            text=True,
            timeout=8
        )

        output = result.stdout

        times = re.findall(
            r"time[=<]\s*(\d+)\s*ms",
            output,
            re.I
        )

        loss = re.search(
            r"\((\d+)%\s*loss\)",
            output,
            re.I
        )

        average = (
            round(sum(map(int, times)) / len(times), 1)
            if times else None
        )

        return average, int(loss.group(1)) if loss else None

    except Exception:
        return None, None


class RouterInspector:
    def __init__(self, log):
        self.log = log
        self.stop_event = threading.Event()
        self.browser = None
        self.page = None
        self.playwright = None
        self.context = None
        self.visited = set()
        self.base_origin = None
        self.running = False

    def say(self, text):
        self.log(text)

    def same_origin(self, url):
        try:
            parsed = urlparse(url)
            return (
                parsed.scheme in ("http", "https")
                and parsed.netloc == self.base_origin
            )
        except Exception:
            return False

    def inspect_html(self, page):
        try:
            html = page.content()
            soup = BeautifulSoup(html, "html.parser")

            title = soup.title.get_text(
                strip=True
            ) if soup.title else "Untitled page"

            self.say(f"PAGE: {title}")
            self.say(f"URL: {page.url}")

            forms = soup.find_all("form")
            self.say(f"Forms found: {len(forms)}")

            for index, form in enumerate(forms, 1):
                fields = []

                for element in form.find_all(
                    ["input", "select", "textarea"]
                ):
                    name = (
                        element.get("name")
                        or element.get("id")
                        or element.get("type")
                    )

                    if name:
                        fields.append(name)

                self.say(
                    f"Form {index}: {', '.join(fields) or 'No named fields'}"
                )

            text = soup.get_text(" ", strip=True)

            interesting = [
                "SSID", "Channel", "Frequency",
                "Signal", "Uptime", "Firmware",
                "DHCP", "Gateway", "Connected Devices",
                "Wireless", "Transmit Power", "Security"
            ]

            found = []

            for keyword in interesting:
                if keyword.lower() in text.lower():
                    found.append(keyword)

            if found:
                self.say(
                    "Recognized information: " + ", ".join(found)
                )

            return soup

        except Exception as error:
            self.say(f"HTML inspection error: {error}")
            return None

    def identify_login_form(self, page):
        try:
            forms = page.locator("form")
            count = min(forms.count(), 20)

            for i in range(count):
                form = forms.nth(i)

                passwords = form.locator(
                    'input[type="password"]'
                )

                if passwords.count() > 0:
                    return form

            return None

        except Exception:
            return None

    def login(self, page, username, password):
        self.say("Looking for a router login form...")

        form = self.identify_login_form(page)

        if form is None:
            self.say("No standard password form detected.")
            return False

        self.say("Login form detected.")

        try:
            password_field = form.locator(
                'input[type="password"]'
            ).first

            candidates = form.locator(
                'input:not([type="password"])'
            )

            username_field = None

            for i in range(candidates.count()):
                field = candidates.nth(i)

                try:
                    field_type = field.get_attribute("type") or ""
                    name = (
                        field.get_attribute("name") or ""
                    ).lower()
                    field_id = (
                        field.get_attribute("id") or ""
                    ).lower()

                    if field_type in (
                        "hidden", "submit", "button",
                        "checkbox", "radio"
                    ):
                        continue

                    if any(
                        word in name + " " + field_id
                        for word in [
                            "user", "login", "account",
                            "name", "admin"
                        ]
                    ):
                        username_field = field
                        break

                except Exception:
                    continue

            if username_field is None:
                self.say(
                    "Could not confidently identify the username field."
                )
                return False

            username_field.fill(username)
            password_field.fill(password)

            self.say("Credentials filled locally in the router form.")
            self.say("Submitting the detected login form...")

            submit = form.locator(
                'button[type="submit"], '
                'input[type="submit"], '
                'button:not([type])'
            )

            if submit.count() == 0:
                self.say(
                    "No standard submit button found. "
                    "Please submit the login manually."
                )
                return False

            submit.first.click(timeout=5000)

            page.wait_for_load_state(
                "domcontentloaded",
                timeout=10000
            )

            time.sleep(2)

            self.say("Login form submitted. Checking resulting page.")

            if page.locator(
                'input[type="password"]'
            ).count() == 0:
                self.say(
                    "Password field no longer visible. "
                    "Login may have succeeded."
                )
                return True

            self.say(
                "A password field remains. "
                "Authentication could not be confirmed."
            )

            return False

        except Exception as error:
            self.say(f"Login automation stopped: {error}")
            return False

    def find_pages(self, page):
        soup = self.inspect_html(page)

        if soup is None:
            return []

        links = []

        for anchor in soup.find_all("a", href=True):
            href = urljoin(page.url, anchor["href"])
            label = anchor.get_text(" ", strip=True)

            if not self.same_origin(href):
                continue

            combined = (
                label + " " + href
            ).lower()

            if any(word in combined for word in KEYWORDS):
                if href not in self.visited:
                    links.append((href, label or href))

        return links

    def start(self, ip, username, password):
        self.stop_event.clear()
        self.running = True

        try:
            self.playwright = sync_playwright().start()

            self.browser = self.playwright.chromium.launch(
                headless=False
            )

            self.context = self.browser.new_context(
                ignore_https_errors=True
            )

            self.page = self.context.new_page()

            self.page.set_default_timeout(8000)

            self.base_origin = ip

            urls = [
                f"http://{ip}/",
                f"https://{ip}/"
            ]

            connected = False

            for url in urls:
                try:
                    self.say(f"Connecting to {url}")

                    self.page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=12000
                    )

                    connected = True
                    self.base_origin = urlparse(
                        self.page.url
                    ).netloc

                    self.say("Router interface reached.")
                    break

                except Exception as error:
                    self.say(f"Connection failed: {error}")

            if not connected:
                self.say("Could not open router interface.")
                return

            self.inspect_html(self.page)

            if username or password:
                self.login(
                    self.page,
                    username,
                    password
                )

            # Discover pages on the same router.
            for depth in range(3):
                if self.stop_event.is_set():
                    break

                links = self.find_pages(self.page)

                if not links:
                    self.say("No additional relevant links found.")
                    break

                href, label = links[0]

                self.visited.add(href)

                self.say(
                    f"Inspecting section {depth + 1}: {label}"
                )

                try:
                    self.page.goto(
                        href,
                        wait_until="domcontentloaded",
                        timeout=10000
                    )

                    self.inspect_html(self.page)

                except Exception as error:
                    self.say(f"Page navigation failed: {error}")

            self.say("Initial router inspection completed.")
            self.say(
                "The controlled browser remains open. "
                "You can inspect it manually."
            )

            # Keep the controlled browser available.
            while not self.stop_event.wait(0.25):
                if self.browser is None:
                    break

        except Exception as error:
            self.say(f"Router engine error: {error}")

        finally:
            self.cleanup()

    def cleanup(self):
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass

        try:
            if self.playwright:
                self.playwright.stop()
        except Exception:
            pass

        self.browser = None
        self.page = None
        self.context = None
        self.playwright = None
        self.running = False

        self.say("Router browser closed.")

    def stop(self):
        self.stop_event.set()


class WiFiOptimizer:
    def __init__(self, root):
        self.root = root
        self.root.title("WiFi Optimizer PRO")
        self.root.geometry("1050x850")
        self.root.configure(bg=BG)

        self.messages = queue.Queue()
        self.engine = RouterInspector(self.add_log)
        self.worker = None

        self.build_ui()
        self.process_queue()

    def build_ui(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=20, pady=15)

        tk.Label(
            header,
            text="WiFi Optimizer PRO",
            font=("Segoe UI", 25, "bold"),
            bg=BG,
            fg=FG
        ).pack(anchor="w")

        tk.Label(
            header,
            text="Universal router inspection and network diagnostics",
            font=("Segoe UI", 10),
            bg=BG,
            fg=MUTED
        ).pack(anchor="w")

        self.make_router_panel()
        self.make_network_panel()
        self.make_log_panel()

    def make_router_panel(self):
        panel = tk.Frame(self.root, bg=PANEL)
        panel.pack(fill="x", padx=20, pady=8)

        tk.Label(
            panel,
            text="Router Connection",
            font=("Segoe UI", 13, "bold"),
            bg=PANEL,
            fg=FG
        ).pack(anchor="w", padx=15, pady=10)

        form = tk.Frame(panel, bg=PANEL)
        form.pack(fill="x", padx=15, pady=5)

        self.ip = self.entry(form, "Router IP", get_gateway(), 0)
        self.username = self.entry(form, "Username", "", 1)
        self.password = self.entry(form, "Password", "", 2)

        self.show = tk.BooleanVar(value=True)

        tk.Checkbutton(
            form,
            text="Show password",
            variable=self.show,
            command=self.toggle_password,
            bg=PANEL,
            fg=FG,
            selectcolor=BG,
            activebackground=PANEL
        ).grid(row=2, column=3, padx=10)

        buttons = tk.Frame(panel, bg=PANEL)
        buttons.pack(fill="x", padx=12, pady=12)

        self.button(
            buttons,
            "START ROUTER INSPECTION",
            self.start_inspection,
            ACCENT
        ).pack(side="left", padx=5)

        self.button(
            buttons,
            "STOP / CLOSE",
            self.stop_inspection,
            "#49303b"
        ).pack(side="left", padx=5)

        self.button(
            buttons,
            "PING ROUTER",
            self.ping_router,
            "#263b52"
        ).pack(side="left", padx=5)

        self.router_status = tk.Label(
            panel,
            text="Waiting for router connection",
            bg=PANEL,
            fg=MUTED
        )
        self.router_status.pack(anchor="w", padx=18, pady=8)

    def entry(self, parent, label, value, row):
        tk.Label(
            parent,
            text=label,
            bg=PANEL,
            fg=MUTED
        ).grid(row=row, column=0, sticky="w", padx=5, pady=7)

        entry = tk.Entry(
            parent,
            bg=BG,
            fg=FG,
            insertbackground=FG,
            relief="flat",
            width=30
        )

        entry.grid(row=row, column=1, padx=8, pady=7)
        entry.insert(0, value)

        if label == "Password":
            entry.config(show="")

        return entry

    def toggle_password(self):
        self.password.config(
            show="" if self.show.get() else "*"
        )

    def make_network_panel(self):
        panel = tk.Frame(self.root, bg=PANEL)
        panel.pack(fill="x", padx=20, pady=8)

        tk.Label(
            panel,
            text="Network Diagnostics",
            font=("Segoe UI", 13, "bold"),
            bg=PANEL,
            fg=FG
        ).pack(anchor="w", padx=15, pady=10)

        self.network_info = tk.Label(
            panel,
            text="Gateway: " + (get_gateway() or "Unavailable"),
            bg=PANEL,
            fg=FG,
            justify="left"
        )

        self.network_info.pack(anchor="w", padx=18, pady=10)

    def make_log_panel(self):
        panel = tk.Frame(self.root, bg=PANEL)
        panel.pack(
            fill="both",
            expand=True,
            padx=20,
            pady=8
        )

        tk.Label(
            panel,
            text="Live Activity Log",
            font=("Segoe UI", 13, "bold"),
            bg=PANEL,
            fg=FG
        ).pack(anchor="w", padx=15, pady=10)

        self.log = tk.Text(
            panel,
            bg="#080d14",
            fg="#b8d5f5",
            insertbackground=FG,
            relief="flat",
            font=("Consolas", 9),
            wrap="word"
        )

        self.log.pack(
            fill="both",
            expand=True,
            padx=12,
            pady=10
        )

        self.log.config(state="disabled")

    def button(self, parent, text, command, color):
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=color,
            fg="white",
            activebackground=ACCENT,
            activeforeground="white",
            relief="flat",
            borderwidth=0,
            padx=15,
            pady=10,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2"
        )

    def add_log(self, text):
        self.messages.put(text)

    def process_queue(self):
        while True:
            try:
                message = self.messages.get_nowait()

                self.log.config(state="normal")
                self.log.insert("end", message + "\n")
                self.log.see("end")
                self.log.config(state="disabled")

                self.router_status.config(text=message)

            except queue.Empty:
                break

        self.root.after(100, self.process_queue)

    def start_inspection(self):
        if self.worker and self.worker.is_alive():
            messagebox.showwarning(
                "Already running",
                "Router inspection is already running."
            )
            return

        ip = self.ip.get().strip()
        username = self.username.get()
        password = self.password.get()

        try:
            ipaddress.ip_address(ip)
        except ValueError:
            messagebox.showerror(
                "Invalid IP",
                "Enter a valid router IP address."
            )
            return

        if not messagebox.askyesno(
            "Router inspection",
            "Connect to this router and inspect its web interface?\n\n"
            "Credentials will only be used for this local router session."
        ):
            return

        self.worker = threading.Thread(
            target=self.engine.start,
            args=(ip, username, password),
            daemon=True
        )

        self.worker.start()

    def stop_inspection(self):
        self.engine.stop()
        self.add_log("Closing router inspection...")

    def ping_router(self):
        ip = self.ip.get().strip()

        try:
            ipaddress.ip_address(ip)
        except ValueError:
            messagebox.showerror(
                "Invalid IP",
                "Enter a valid router IP."
            )
            return

        def work():
            average, loss = ping(ip)

            if average is None:
                self.add_log(
                    f"Router {ip}: no ping response. "
                    f"Packet loss: {loss}%"
                )
            else:
                self.add_log(
                    f"Router {ip}: {average} ms average latency, "
                    f"{loss}% packet loss."
                )

        threading.Thread(target=work, daemon=True).start()


if __name__ == "__main__":
    root = tk.Tk()
    app = WiFiOptimizer(root)
    root.mainloop()
