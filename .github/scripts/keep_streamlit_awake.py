"""Keep the Streamlit Community Cloud app awake (and wake it if asleep).

Why a real browser instead of curl:
- Free Streamlit Cloud apps sleep after 12 hours without traffic.
- A sleeping app shows a "Zzzz ... gone to sleep" page whose wake-up
  button must be CLICKED in a browser; a plain HTTP GET just returns
  that page (HTTP 200) and never wakes the app. The old curl ping every
  2 days therefore did nothing.
- Visiting the app in a real (headless Chrome) browser -- which opens
  the websocket session -- counts as traffic and resets the 12h timer.
  If the app is already asleep, the script clicks
  "Yes, get this app back up!" for it and waits until the app is back.

Exit code 0 = app awake at the end. Exit 1 = could not confirm (the
GitHub Actions run shows red so the owner notices).
"""

import os
import sys
import time

APP_URL = os.environ.get(
    "APP_URL",
    "https://contract-monitor-qzrddgkj8hzsn8h5upggmr.streamlit.app",
).rstrip("/")

WAKE_BUTTON_XPATHS = [
    "//button[contains(normalize-space(.), 'get this app back up')]",
    "//button[contains(normalize-space(.), 'back up')]",
    "//*[contains(normalize-space(.), 'gone to sleep')]/following::button[1]",
]

# How long to wait for the app to boot after clicking the wake button.
WAKE_TIMEOUT_SECONDS = 600
# How long to look for the wake button / a loaded app on first visit.
VISIT_TIMEOUT_SECONDS = 120
# Dwell time after the app is confirmed up, so the visit registers.
DWELL_SECONDS = 20


def health_ok():
    """True when Streamlit's health endpoint answers 'ok' (app is up)."""
    try:
        import requests
        r = requests.get(f"{APP_URL}/_stcore/health", timeout=15)
        return r.status_code == 200 and r.text.strip().lower() == "ok"
    except Exception:
        return False


def _enter_app_frame(driver):
    """Switches into the Streamlit app iframe (title='streamlitApp').

    On Community Cloud the app itself runs inside an iframe of a wrapper
    page, so the app DOM / sleep page are not in the top document.
    Returns True if a frame was entered.
    """
    from selenium.webdriver.common.by import By
    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    try:
        frames = driver.find_elements(
            By.CSS_SELECTOR, 'iframe[title="streamlitApp"]')
        if frames:
            driver.switch_to.frame(frames[0])
            return True
    except Exception:
        pass
    return False


def _find_wake_button_here(driver):
    from selenium.webdriver.common.by import By
    for xpath in WAKE_BUTTON_XPATHS:
        try:
            buttons = driver.find_elements(By.XPATH, xpath)
            for btn in buttons:
                if btn.is_displayed() and btn.is_enabled():
                    return btn
        except Exception:
            continue
    return None


def find_wake_button(driver):
    _enter_app_frame(driver)
    button = _find_wake_button_here(driver)
    if button is not None:
        return button
    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    return _find_wake_button_here(driver)


def _source_says_asleep(driver):
    try:
        src = (driver.page_source or "").lower()
        return "gone to sleep" in src or "get this app back up" in src
    except Exception:
        return False


def page_says_asleep(driver):
    _enter_app_frame(driver)
    if _source_says_asleep(driver):
        return True
    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    return _source_says_asleep(driver)


def app_loaded(driver):
    """True when the real Streamlit app UI is mounted and finished booting.

    The /_stcore/health endpoint is not reliably proxied on Community
    Cloud (it returns the wrapper page even when awake), so the app's
    own DOM markers inside the iframe are the 'awake' signal. A visible
    progressbar means the app frame is still booting after a wake click.
    """
    from selenium.webdriver.common.by import By
    _enter_app_frame(driver)
    try:
        for el in driver.find_elements(By.CSS_SELECTOR, '[role="progressbar"]'):
            if el.is_displayed():
                return False
        for css in ('[data-testid="stAppViewContainer"]',
                    '[data-testid="stSidebar"]',
                    '[data-testid="stHeader"]',
                    '.stApp'):
            for el in driver.find_elements(By.CSS_SELECTOR, css):
                if el.is_displayed():
                    return True
    except Exception:
        pass
    return False


def main():
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1280,900")

    print(f"Opening {APP_URL} in headless Chrome ...", flush=True)
    driver = webdriver.Chrome(options=options)
    try:
        driver.get(APP_URL)

        deadline = time.time() + VISIT_TIMEOUT_SECONDS
        while time.time() < deadline:
            if page_says_asleep(driver):
                button = find_wake_button(driver)
                if button is not None:
                    print("App is asleep -- clicking the wake-up button.", flush=True)
                    try:
                        button.click()
                    except Exception:
                        # Fallback: submit via JS if the click is intercepted.
                        driver.execute_script("arguments[0].click();", button)
                    break
                print("Sleeping page shown but wake button not clickable yet.", flush=True)
            elif health_ok() or app_loaded(driver):
                print("App is already awake -- dwelling so the visit counts.", flush=True)
                time.sleep(DWELL_SECONDS)
                return 0
            time.sleep(5)
        else:
            # No wake button found and health never answered: report & fail.
            print("ERROR: neither awake app nor wake button appeared.", flush=True)
            try:
                print(f"Title: {driver.title!r}", flush=True)
                _enter_app_frame(driver)
                print(f"Frame source preview: {(driver.page_source or '')[:500]!r}", flush=True)
            except Exception:
                pass
            return 1

        # Wake button clicked: poll the health endpoint until the app boots.
        print("Wake requested -- waiting for the app to come back ...", flush=True)
        wake_deadline = time.time() + WAKE_TIMEOUT_SECONDS
        last_log = 0.0
        while time.time() < wake_deadline:
            if health_ok() or app_loaded(driver):
                print("App is back up -- dwelling so the visit counts.", flush=True)
                time.sleep(DWELL_SECONDS)
                return 0
            if page_says_asleep(driver):
                button = find_wake_button(driver)
                if button is not None:
                    try:
                        button.click()
                        print("Clicked wake-up button again.", flush=True)
                    except Exception:
                        pass
            if time.time() - last_log >= 60:
                last_log = time.time()
                print("  ... still booting", flush=True)
            time.sleep(10)

        print("ERROR: app did not come back within the wake timeout.", flush=True)
        return 1
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
