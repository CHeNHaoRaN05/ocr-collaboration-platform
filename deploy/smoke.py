"""Run only on a disposable deployment. Creates a one-page job and consumes quota."""
from io import BytesIO
from time import monotonic, sleep

import httpx
from PIL import Image, ImageDraw, ImageFont


def verify(accounts) -> None:
    with httpx.Client(base_url="http://web/api/v1/", timeout=20, trust_env=False) as client:
        for role, email, password in accounts:
            session = client.post("auth/login", json={"email": email, "password": password})
            login = session.raise_for_status().json()
            assert login["role"] == role, "Demo role mismatch"
            if role == "user":
                client.headers["Authorization"] = "Bearer " + login["access_token"]

        caps = client.get("ocr-host/capabilities").raise_for_status().json()
        assert caps["mounted"] and caps["device"] == "cpu"
        content = BytesIO()
        with Image.new("RGB", (620, 160), "white") as page:
            ImageDraw.Draw(page).text((40, 38), "OCR TEST 12345", fill="black",
                                      font=ImageFont.load_default(size=62))
            page.save(content, format="PNG")
        upload = client.post("files", files={"file": ("check.png", content.getvalue(), "image/png")})
        document = upload.raise_for_status().json()
        assert document["page_count"] == 1
        job = client.post("ocr/jobs", json={"file_id": document["id"], "pages": [1]})
        endpoint = "ocr/jobs/" + job.raise_for_status().json()["id"]
        deadline = monotonic() + 240
        while monotonic() < deadline:
            status = client.get(endpoint).raise_for_status().json()["status"]
            if status == "succeeded":
                break
            if status not in {"queued", "running", "retry_wait"}:
                raise RuntimeError(f"OCR job ended with {status}")
            sleep(3)
        else:
            raise TimeoutError("CPU OCR did not complete within 240 seconds")
        pages = client.get(endpoint + "/pages").raise_for_status().json()
        assert len(pages) == 1 and pages[0]["status"] == "succeeded"
        result = pages[0]["result"]
        assert result["blocks"] and "12345" in "".join(result["text"].split()), "Unexpected OCR text"
        print("All three roles logged in. The CPU worker recognized the synthetic page.")
