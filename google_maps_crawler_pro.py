#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Google Maps İşletme Bilgisi Toplayıcı (Pro)

Google Maps üzerinden işletme bilgilerini (isim, telefon, adres, koordinat vb.)
çoklu thread desteğiyle toplayan Selenium tabanlı web kazıyıcı.

Yazar  : Rojin Delal Dinçer
"""

from __future__ import annotations

import argparse
import csv
import os
import queue
import re
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from typing import Any, Final, Optional, TypedDict

import pandas as pd
from colorama import Fore, Style, init
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.webdriver import WebDriver
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

# ---------------------------------------------------------------------------
# Sabitler ve tip tanımları
# ---------------------------------------------------------------------------

# Renkli loglama için colorama başlatılır
init(autoreset=True)

# Thread-safe CSV yazımı için kilit nesnesi
csv_lock: Final[threading.Lock] = threading.Lock()

# ChromeDriver yolu (thread'ler başlamadan önce bir kez çözülür)
_chromedriver_path: Optional[str] = None

# CSV çıktı sütunları
CSV_FIELDNAMES: Final[list[str]] = [
    "isim",
    "telefon",
    "website",
    "adres",
    "puan",
    "yorum_sayisi",
    "calisma_saatleri",
    "kategori",
    "keyword",
    "enlem",
    "boylam",
]

# Anahtar kelime ve konum çifti tipi
KeywordLocationPair = tuple[str, str]


class BusinessInfo(TypedDict):
    """İşletme bilgisi sözlük yapısı."""

    isim: str
    telefon: str
    website: str
    adres: str
    puan: str
    yorum_sayisi: str
    calisma_saatleri: str
    kategori: str
    keyword: str
    enlem: str
    boylam: str


# ---------------------------------------------------------------------------
# Loglama fonksiyonları
# ---------------------------------------------------------------------------


def get_timestamp() -> str:
    """Geçerli zaman damgasını döndürür."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log_info(message: str) -> None:
    """Bilgi seviyesinde log mesajı yazdırır."""
    print(f"{Style.BRIGHT}{Fore.GREEN}[{get_timestamp()} - BİLGİ]    {message}")


def log_warning(message: str) -> None:
    """Uyarı seviyesinde log mesajı yazdırır."""
    print(f"{Style.BRIGHT}{Fore.YELLOW}[{get_timestamp()} - UYARI] {message}")


def log_error(message: str) -> None:
    """Hata seviyesinde log mesajı yazdırır."""
    print(f"{Style.BRIGHT}{Fore.RED}[{get_timestamp()} - HATA]   {message}")


def log_thread(thread_id: int, message: str) -> None:
    """Belirli bir thread'e ait log mesajı yazdırır."""
    print(f"{Style.BRIGHT}{Fore.CYAN}[{get_timestamp()} - THREAD-{thread_id}] {message}")


# ---------------------------------------------------------------------------
# Veri temizleme fonksiyonları
# ---------------------------------------------------------------------------


def clean_text(text: Optional[str]) -> str:
    """Metni özel karakterlerden temizler ve fazla boşlukları kaldırır."""
    if not text:
        return ""
    cleaned: str = re.sub(r"[^\w\s.,!?()/:&+@-]", "", str(text))
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def extract_rating(text: Optional[str]) -> str:
    """Rating metninden sayısal puan değerini çıkarır."""
    if not text:
        return ""
    match: Optional[re.Match[str]] = re.search(r"(\d+[.,]?\d*)", str(text))
    return match.group(1).replace(",", ".") if match else ""


def extract_review_count(text: Optional[str]) -> str:
    """Yorum sayısını metinden çıkarır."""
    if not text:
        return ""
    match: Optional[re.Match[str]] = re.search(r"(\d+)", str(text))
    return match.group(1) if match else ""


def clean_hours(text: Optional[str]) -> str:
    """Çalışma saatleri metnini temizler."""
    if not text:
        return ""
    cleaned: str = re.sub(r"[\ue5cf\u22c5]", "", str(text))
    return clean_text(cleaned)


# ---------------------------------------------------------------------------
# Tarayıcı yönetimi
# ---------------------------------------------------------------------------


def resolve_chromedriver_path() -> str:
    """
    ChromeDriver yolunu bir kez çözer ve önbelleğe alır.

    webdriver-manager aynı anda birden fazla install() çağrısında dosya kilidi
    kullanır; paralel thread'lerde zaman aşımına yol açar. Bu yüzden yol,
    thread'ler başlamadan önce ana thread'de hazırlanmalıdır.
    """
    global _chromedriver_path

    if _chromedriver_path is None:
        log_info("ChromeDriver indiriliyor / doğrulanıyor (tek seferlik)...")
        _chromedriver_path = ChromeDriverManager().install()
        log_info(f"ChromeDriver hazır: {_chromedriver_path}")

    return _chromedriver_path


def setup_browser(
    thread_id: int,
    chromedriver_path: str,
    is_headless: bool = True,
) -> Optional[WebDriver]:
    """
    Chrome tarayıcıyı yapılandırır ve başlatır.

    Args:
        thread_id: Loglama için thread kimliği.
        is_headless: True ise tarayıcı görünmez modda çalışır.

    Returns:
        Başarılıysa WebDriver nesnesi, aksi halde None.
    """
    try:
        chrome_options = Options()

        if is_headless:
            chrome_options.add_argument("--headless")

        # Temel tarayıcı ayarları
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--window-size=1920,1080")
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
        chrome_options.add_experimental_option("useAutomationExtension", False)

        # Bellek optimizasyonu
        chrome_options.add_argument("--memory-pressure-off")
        chrome_options.add_argument("--max_old_space_size=2048")

        # Hazır chromedriver yolu kullanılır; her thread ayrı install() çağırmaz
        service = Service(chromedriver_path)
        driver: WebDriver = webdriver.Chrome(service=service, options=chrome_options)

        # Bot tespitini zorlaştırmak için webdriver özelliğini gizle
        driver.execute_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        log_thread(thread_id, "Tarayıcı başlatıldı")
        return driver

    except Exception as e:
        log_error(f"Thread-{thread_id}: Tarayıcı başlatılamadı: {e}")
        return None


# ---------------------------------------------------------------------------
# URL yönetimi
# ---------------------------------------------------------------------------


def build_search_url(keyword: str, location: str) -> str:
    """Anahtar kelime ve konuma göre Google Maps arama URL'si oluşturur."""
    query_string: str = f"{keyword} {location}".strip()
    encoded_query: str = urllib.parse.quote_plus(query_string)
    return f"https://www.google.com/maps/search/?api=1&query={encoded_query}"


def open_google_maps(driver: WebDriver, url: str, thread_id: int) -> bool:
    """
    Google Maps arama sayfasını açar ve yüklenmesini bekler.

    Returns:
        Sayfa başarıyla yüklendiyse True, aksi halde False.
    """
    try:
        log_thread(thread_id, "Google Maps açılıyor...")
        driver.get(url)

        # Sonuç listesinin yüklenmesini bekle (esnek XPath)
        WebDriverWait(driver, 20).until(
            EC.presence_of_element_located(
                (By.XPATH, "//div[@role='feed'] | //div[contains(@class, 'section-layout')]")
            )
        )
        log_thread(thread_id, "Google Maps başarıyla yüklendi")
        return True

    except Exception as e:
        log_error(f"Thread-{thread_id}: Google Maps açılamadı: {e}")
        return False


# ---------------------------------------------------------------------------
# Scroll yönetimi
# ---------------------------------------------------------------------------


def get_result_elements(driver: WebDriver, max_results: int = 200) -> list[WebElement]:
    """
    Sayfadaki işletme sonuç elementlerini bulur.

    Birden fazla XPath seçicisi denenir; ilk başarılı sonuç döndürülür.
    """
    selectors: list[str] = [
        "//a[contains(@href, '/maps/place/')]",
        "//div[contains(@class, 'section-result-content')]",
        "//div[@role='feed']//a",
    ]

    for selector in selectors:
        try:
            elements: list[WebElement] = WebDriverWait(driver, 5).until(
                EC.presence_of_all_elements_located((By.XPATH, selector))
            )
            if elements:
                return elements[:max_results]
        except Exception:
            continue

    return []


def scroll_results_container(
    driver: WebDriver,
    thread_id: int,
    max_scrolls: int = 30,
    scroll_pause: float = 4.0,
) -> bool:
    """
    Sonuç listesi container'ında aşağı kaydırarak daha fazla işletme yükler.

    Yükseklik değişmediğinde scroll işlemi erken sonlandırılır.
    """
    try:
        log_thread(thread_id, f"Scroll container'da {max_scrolls} kez scroll yapılıyor...")

        scroll_container: WebElement = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located(
                (By.XPATH, "//div[@role='feed'] | //div[contains(@class, 'scrollable-show')]")
            )
        )

        last_height: int = driver.execute_script(
            "return arguments[0].scrollHeight", scroll_container
        )
        no_change_count: int = 0

        for i in range(max_scrolls):
            try:
                # Container'ın en altına kaydır
                driver.execute_script(
                    "arguments[0].scrollTop = arguments[0].scrollHeight", scroll_container
                )
                time.sleep(scroll_pause)

                new_height: int = driver.execute_script(
                    "return arguments[0].scrollHeight", scroll_container
                )

                if new_height == last_height:
                    no_change_count += 1
                    # 6 kez üst üste değişiklik olmazsa dur
                    if no_change_count >= 6:
                        log_thread(thread_id, "Daha fazla içerik yüklenmiyor, scroll durduruluyor")
                        break
                else:
                    no_change_count = 0
                    last_height = new_height

                # Her 5 scroll'da bir ilerleme raporu
                if i % 5 == 0:
                    current_elements: list[WebElement] = get_result_elements(driver)
                    log_thread(
                        thread_id,
                        f"Scroll {i + 1}/{max_scrolls} - {len(current_elements)} işletme",
                    )

            except Exception as e:
                log_error(f"Thread-{thread_id}: Scroll {i + 1} sırasında hata: {e}")
                continue

        final_count: int = len(get_result_elements(driver))
        log_thread(thread_id, f"Scroll tamamlandı. Toplam {final_count} işletme bulundu")
        return True

    except Exception as e:
        log_error(f"Thread-{thread_id}: Scroll container hatası: {e}")
        return False


# ---------------------------------------------------------------------------
# Koordinat çıkarma
# ---------------------------------------------------------------------------


def extract_coordinates(driver: WebDriver, thread_id: int) -> tuple[str, str]:
    """
    İşletme enlem ve boylam bilgisini URL veya sayfa linklerinden çıkarır.

    Returns:
        (enlem, boylam) çifti; bulunamazsa boş stringler.
    """
    try:
        current_url: str = driver.current_url

        # URL'den @lat,lng formatında koordinat ara
        coord_match: Optional[re.Match[str]] = re.search(
            r"@(-?\d+\.\d+),(-?\d+\.\d+)", current_url
        )
        if coord_match:
            return coord_match.group(1), coord_match.group(2)

        # Alternatif: sayfa içindeki harita linklerini tara
        try:
            map_links: list[WebElement] = driver.find_elements(
                By.XPATH, "//a[contains(@href, '/maps/place/')]"
            )
            for link in map_links:
                href: Optional[str] = link.get_attribute("href")
                if href:
                    coord_match = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", href)
                    if coord_match:
                        return coord_match.group(1), coord_match.group(2)
        except Exception:
            pass

        return "", ""

    except Exception as e:
        log_error(f"Thread-{thread_id}: Koordinat çıkarılamadı: {e}")
        return "", ""


# ---------------------------------------------------------------------------
# İşletme bilgisi çıkarma
# ---------------------------------------------------------------------------


def _empty_business_info() -> BusinessInfo:
    """Boş işletme bilgisi sözlüğü oluşturur."""
    return BusinessInfo(
        isim="",
        telefon="",
        website="",
        adres="",
        puan="",
        yorum_sayisi="",
        calisma_saatleri="",
        kategori="",
        keyword="",
        enlem="",
        boylam="",
    )


def extract_business_info_from_detail_page(
    driver: WebDriver, thread_id: int
) -> BusinessInfo:
    """
    İşletme detay panelindeki tüm bilgileri çıkarır ve temizler.

    Google Maps arayüz değişikliklerine karşı birden fazla CSS/XPath
    seçicisi denenir.
    """
    business_info: BusinessInfo = _empty_business_info()

    try:
        # --- İşletme adı ---
        name_selectors: list[str] = [
            "h1.DUwDvf",
            "h1.fontHeadlineLarge",
            "h1",
            "[data-attrid='title']",
        ]
        for selector in name_selectors:
            try:
                name_element: WebElement = WebDriverWait(driver, 2).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, selector))
                )
                business_info["isim"] = clean_text(name_element.text)
                if business_info["isim"]:
                    break
            except Exception:
                continue

        # --- Telefon numarası ---
        phone_selectors: list[str] = [
            "[data-item-id*='phone']",
            "[data-tooltip*='phone']",
            "button[data-item-id*='phone']",
        ]
        for selector in phone_selectors:
            try:
                phone_element: WebElement = driver.find_element(
                    By.CSS_SELECTOR, f"{selector} .Io6YTe"
                )
                business_info["telefon"] = clean_text(phone_element.text)
                if business_info["telefon"]:
                    break
            except Exception:
                continue

        # --- Web sitesi ---
        website_selectors: list[str] = [
            "[data-item-id*='authority']",
            "[data-tooltip*='website']",
        ]
        for selector in website_selectors:
            try:
                website_element: WebElement = driver.find_element(
                    By.CSS_SELECTOR, f"{selector} .Io6YTe"
                )
                business_info["website"] = clean_text(website_element.text)
                if business_info["website"]:
                    break
            except Exception:
                continue

        # --- Adres ---
        address_selectors: list[str] = [
            "[data-item-id*='address']",
            "[data-tooltip*='address']",
        ]
        for selector in address_selectors:
            try:
                address_element: WebElement = driver.find_element(
                    By.CSS_SELECTOR, f"{selector} .Io6YTe"
                )
                business_info["adres"] = clean_text(address_element.text)
                if business_info["adres"]:
                    break
            except Exception:
                continue

        # --- Puan ve yorum sayısı ---
        rating_selectors: list[str] = [
            "[aria-label*='yıldız']",
            ".fontDisplayLarge",
            "[role='img'][aria-label*='.']",
        ]
        for selector in rating_selectors:
            try:
                rating_element: WebElement = driver.find_element(By.CSS_SELECTOR, selector)
                rating_text: str = (
                    rating_element.get_attribute("aria-label") or rating_element.text
                )
                business_info["puan"] = extract_rating(rating_text)
                if business_info["puan"]:
                    break
            except Exception:
                continue

        reviews_xpaths: list[str] = [
            "//button[contains(@jslog, '145620')]",
            "//button[contains(., 'yorum')]",
            "//div[contains(., 'yorum')]",
        ]
        for xpath in reviews_xpaths:
            try:
                reviews_element: WebElement = driver.find_element(By.XPATH, xpath)
                business_info["yorum_sayisi"] = extract_review_count(reviews_element.text)
                if business_info["yorum_sayisi"]:
                    break
            except Exception:
                continue

        # --- Kategori ---
        category_selectors: list[str] = [
            "button.DkEaL",
            "[data-item-id*='category']",
            ".fontBodyMedium",
        ]
        for selector in category_selectors:
            try:
                category_element: WebElement = driver.find_element(By.CSS_SELECTOR, selector)
                business_info["kategori"] = clean_text(category_element.text)
                if business_info["kategori"]:
                    break
            except Exception:
                continue

        # --- Çalışma saatleri ---
        hours_selectors: list[str] = [
            ".MkV9",
            "[data-item-id*='hours']",
            ".t39EBf",
        ]
        for selector in hours_selectors:
            try:
                hours_element: WebElement = driver.find_element(By.CSS_SELECTOR, selector)
                business_info["calisma_saatleri"] = clean_hours(hours_element.text)
                if business_info["calisma_saatleri"]:
                    break
            except Exception:
                continue

        # --- Koordinatlar ---
        enlem, boylam = extract_coordinates(driver, thread_id)
        business_info["enlem"] = enlem
        business_info["boylam"] = boylam

    except Exception as e:
        log_error(f"Thread-{thread_id}: İşletme bilgileri çıkarılırken hata: {e}")

    return business_info


# ---------------------------------------------------------------------------
# CSV yazımı ve thread işleme
# ---------------------------------------------------------------------------


def write_business_data_to_csv(output_file: str, business_data: list[BusinessInfo]) -> None:
    """İşletme verilerini thread-safe şekilde CSV dosyasına yazar."""
    with csv_lock:
        file_exists: bool = os.path.isfile(output_file)
        with open(output_file, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDNAMES)
            if not file_exists:
                writer.writeheader()
            writer.writerows(business_data)


def process_search_keyword(
    thread_id: int,
    keyword_location_pair: KeywordLocationPair,
    output_file: str,
    chromedriver_path: str,
    is_headless: bool = True,
) -> None:
    """
    Tek bir anahtar kelime + konum aramasını işler.

    Arama yapar, sonuçları scroll eder, her işletmeye tıklayıp
    detay bilgilerini çıkarır ve CSV'ye kaydeder.
    """
    keyword, location = keyword_location_pair
    driver: Optional[WebDriver] = None

    try:
        driver = setup_browser(thread_id, chromedriver_path, is_headless)
        if not driver:
            return

        search_url: str = build_search_url(keyword, location)
        if not open_google_maps(driver, search_url, thread_id):
            return

        # Scroll ile daha fazla işletme yükle
        if not scroll_results_container(driver, thread_id, max_scrolls=10, scroll_pause=1.0):
            log_thread(thread_id, "Scroll başarısız, devam ediliyor...")

        elements: list[WebElement] = get_result_elements(driver, max_results=100)

        if not elements:
            log_thread(thread_id, f"'{keyword} {location}' için hiç işletme bulunamadı!")
            return

        log_thread(thread_id, f"'{keyword} {location}' için {len(elements)} işletme bulundu")

        business_data: list[BusinessInfo] = []
        processed_names: set[str] = set()

        # İlk 50 işletmeyi işle (performans sınırı)
        for element in elements[:50]:
            try:
                # İşletme kartına tıkla
                driver.execute_script("arguments[0].click();", element)
                time.sleep(1.5)

                business_info: BusinessInfo = extract_business_info_from_detail_page(
                    driver, thread_id
                )
                business_info["keyword"] = f"{keyword} {location}".strip()

                # Aynı isimli işletmeleri tekrar kaydetme
                business_name: str = business_info.get("isim", "")
                if business_name and business_name not in processed_names:
                    processed_names.add(business_name)
                    business_data.append(business_info)

                    if len(business_data) % 5 == 0:
                        log_thread(
                            thread_id,
                            f"'{keyword} {location}' - {len(business_data)} işletme işlendi",
                        )

            except Exception:
                continue

        if business_data:
            write_business_data_to_csv(output_file, business_data)
            log_thread(
                thread_id,
                f"✅ '{keyword} {location}' - {len(business_data)} işletme kaydedildi",
            )
        else:
            log_thread(thread_id, f"⚠️ '{keyword} {location}' - Kaydedilecek veri bulunamadı")

    except Exception as e:
        log_error(f"Thread-{thread_id}: '{keyword} {location}' işlenirken hata: {e}")

    finally:
        if driver:
            driver.quit()


def worker(
    thread_id: int,
    task_queue: queue.Queue[KeywordLocationPair],
    output_file: str,
    chromedriver_path: str,
    is_headless: bool,
) -> None:
    """Kuyruktan görev alıp işleyen thread worker fonksiyonu."""
    while True:
        try:
            keyword_location: KeywordLocationPair = task_queue.get_nowait()
        except queue.Empty:
            break

        try:
            process_search_keyword(
                thread_id, keyword_location, output_file, chromedriver_path, is_headless
            )
        finally:
            task_queue.task_done()


def read_keywords_from_file(file_path: str) -> list[KeywordLocationPair]:
    """
    Metin dosyasından anahtar kelime ve konum çiftlerini okur.

    Dosya formatı (her satır):
        anahtar_kelime, konum
    veya sadece:
        anahtar_kelime

    '#' ile başlayan satırlar yorum olarak atlanır.
    """
    keyword_location_pairs: list[KeywordLocationPair] = []

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    if "," in line:
                        parts: list[str] = line.split(",", 1)
                        keyword: str = parts[0].strip()
                        location: str = parts[1].strip()
                        keyword_location_pairs.append((keyword, location))
                    else:
                        keyword_location_pairs.append((line, ""))

        log_info(f"Dosyadan {len(keyword_location_pairs)} keyword/location çifti okundu")
        return keyword_location_pairs

    except Exception as e:
        log_error(f"Keyword dosyası okunamadı: {e}")
        return []


def print_usage_summary() -> None:
    """Komut satırı kullanım özetini ekrana yazdırır."""
    print(f"\n{Fore.YELLOW}Kullanım:")
    print(
        f"  {Fore.WHITE}python google_maps_crawler_pro.py "
        f"--file kombinasyonlar.txt --threads 4 --output sonuc.csv --headless"
    )
    print(f"\n{Fore.YELLOW}Örnek kombinasyon oluşturmak için:")
    print(f"  {Fore.WHITE}python csv_combination_generator.py --create-sample")
    print(
        f"  {Fore.WHITE}python csv_combination_generator.py "
        f"--csv-file il_ilce_ornek.csv --category-file kategoriler_ornek.txt "
        f"--output kombinasyonlar.txt"
    )


def print_result_summary(output_file: str) -> None:
    """Toplanan verilerin özet istatistiklerini yazdırır."""
    if not os.path.exists(output_file):
        return

    try:
        df: pd.DataFrame = pd.read_csv(output_file)
        total_businesses: int = len(df)
        log_info(f"📊 SONUÇ: Toplam {total_businesses} işletme kaydedildi")
        log_info(f"📞 Telefon: {df['telefon'].notna().sum()}")
        log_info(f"🌐 Website: {df['website'].notna().sum()}")
        log_info(f"⭐ Puan: {df['puan'].notna().sum()}")
        log_info(f"📍 Koordinat: {df['enlem'].notna().sum()}")
    except Exception as e:
        log_error(f"Sonuçlar okunamadı: {e}")


def parse_arguments(argv: Optional[list[str]] = None) -> argparse.Namespace:
    """Komut satırı argümanlarını ayrıştırır."""
    parser = argparse.ArgumentParser(
        description="Google Maps İşletme Bilgisi Toplayıcı - Koordinatlı & Threadli Versiyon",
        epilog="Yazar: Rojin Delal Dinçer",
    )
    parser.add_argument(
        "--threads",
        help="Paralel çalışacak thread sayısı",
        type=int,
        default=3,
    )
    parser.add_argument(
        "--file",
        help="Keyword dosyası yolu (her satırda: anahtar_kelime, konum)",
        type=str,
        required=False,
    )
    parser.add_argument(
        "--output",
        help="Çıktı CSV dosyası yolu",
        type=str,
        default="google_maps_data.csv",
    )
    parser.add_argument(
        "--headless",
        help="Tarayıcıyı görünmez modda çalıştır",
        action="store_true",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> None:
    """Ana program giriş noktası."""
    args = parse_arguments(argv)

    if not args.file:
        log_error("--file parametresi gereklidir")
        print_usage_summary()
        return

    keyword_location_pairs: list[KeywordLocationPair] = read_keywords_from_file(args.file)

    if not keyword_location_pairs:
        log_error("İşlenecek keyword bulunamadı")
        return

    log_info(f"Toplam {len(keyword_location_pairs)} arama kombinasyonu işlenecek")
    log_info(f"{args.threads} thread ile çalıştırılacak")
    log_info(f"Çıktı dosyası: {args.output}")

    # Önceki çalıştırmadan kalan dosyayı temizle
    if os.path.exists(args.output):
        os.remove(args.output)

    # ChromeDriver'ı thread'ler başlamadan önce hazırla (kilit çakışmasını önler)
    try:
        chromedriver_path: str = resolve_chromedriver_path()
    except Exception as e:
        log_error(f"ChromeDriver hazırlanamadı: {e}")
        return

    # Görev kuyruğunu doldur
    task_queue: queue.Queue[KeywordLocationPair] = queue.Queue()
    for pair in keyword_location_pairs:
        task_queue.put(pair)

    # Thread havuzunu başlat
    threads: list[threading.Thread] = []
    thread_count: int = min(args.threads, len(keyword_location_pairs))

    for i in range(thread_count):
        thread = threading.Thread(
            target=worker,
            args=(i + 1, task_queue, args.output, chromedriver_path, args.headless),
            daemon=True,
        )
        thread.start()
        threads.append(thread)

    start_time: float = time.time()

    try:
        task_queue.join()

        for thread in threads:
            thread.join(timeout=10)

        elapsed_time: float = time.time() - start_time
        log_info(f"Tüm thread'ler tamamlandı - Toplam süre: {elapsed_time:.2f} saniye")

    except KeyboardInterrupt:
        log_warning("Kullanıcı tarafından durduruldu")

    print_result_summary(args.output)


if __name__ == "__main__":
    main()
