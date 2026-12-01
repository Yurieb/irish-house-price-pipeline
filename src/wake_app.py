"""Keeps the live Streamlit app awake.

Streamlit Community Cloud puts an app to sleep after about 12 hours with no visitors, and the next
visitor has to click a button and wait. A plain HTTP request doesn't count as a visit, so this opens
the app in a real (headless) browser and clicks the wake-up button if the app is asleep.

Run by .github/workflows/keep_awake.yml every few hours, or yourself with:
    python src/wake_app.py
"""

import os
import sys

from playwright.sync_api import sync_playwright

APP_URL = os.environ.get("APP_URL", "https://irish-house-price-pipeline-aebk9dcxyvrcgpijabkrxy.streamlit.app")
WAKE_BUTTON = "Yes, get this app back up!"
PAGE_LOAD_MS = 20_000  # the sleep page and the app are both drawn by javascript, so give it time
WAKE_UP_MS = 90_000  # a sleeping app takes about a minute to start


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(APP_URL, timeout=60_000)
        page.wait_for_timeout(PAGE_LOAD_MS)

        button = page.get_by_role("button", name=WAKE_BUTTON)
        if button.count() == 0:
            print("The app is awake.")
            browser.close()
            return

        print("The app was asleep, waking it up...")
        button.click()
        page.wait_for_timeout(WAKE_UP_MS)
        still_asleep = page.get_by_role("button", name=WAKE_BUTTON).count() > 0
        browser.close()

    if still_asleep:
        sys.exit("The app didn't wake up. Open it in a browser to check.")
    print("The app is awake again.")


if __name__ == "__main__":
    main()
