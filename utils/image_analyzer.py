"""10-layer image analysis pipeline for ID verification."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

try:
    import pytesseract

    HAS_TESSERACT = True
except ImportError:
    HAS_TESSERACT = False


@dataclass
class AnalysisResult:
    passed: bool = False
    rejection_reason: str = ""
    image_hash: str = ""
    # Scores
    tamper_score: float = 0.0
    metadata_score: float = 0.0
    ela_score: float = 0.0
    edge_score: float = 0.0
    noise_score: float = 0.0
    skin_fraction: float = 0.0
    ocr_confidence: float = 0.0
    # Extracted
    username_found: bool = False
    date_found: bool = False
    id_type_valid: bool = False
    age_detected: Optional[int] = None
    dob_extracted: Optional[str] = None
    flags: list[str] = field(default_factory=list)
    # Check statuses for embed display
    checks: dict[str, bool] = field(default_factory=dict)


# ── OCR error substitution table ──────────────────────────────────
OCR_SUBS = str.maketrans({"0": "O", "1": "l", "5": "S", "8": "B", "|": "l", "!": "i", "$": "S"})

# ── Editing software signatures ───────────────────────────────────
EDITOR_TAGS = [
    "photoshop", "gimp", "canva", "pixlr", "affinity", "lightroom",
    "snapseed", "picsart", "adobe", "figma", "illustrator", "sketch",
    "inkscape", "corel", "krita",
]

# ── Government ID keywords ────────────────────────────────────────
GOV_KEYWORDS = [
    "republic", "license", "licence", "passport", "identity", "identification",
    "date of birth", "expiry", "expires", "issued", "national", "driver",
    "government", "department", "ministry", "citizen", "permit", "document",
    "id card", "id number", "personal", "official", "authority",
]

INVALID_KEYWORDS = [
    "student", "school", "membership", "library", "gym", "loyalty",
    "employee", "visitor", "temporary", "discount", "reward",
]

# ── HSV skin tone ranges (H, S, V) min/max ───────────────────────
SKIN_RANGES = [
    ((0, 20, 70), (20, 255, 255)),     # Light warm
    ((0, 30, 50), (25, 200, 255)),      # Medium warm
    ((10, 40, 40), (30, 180, 230)),     # Olive / tan
    ((0, 15, 30), (35, 170, 200)),      # Dark
]


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        return _levenshtein(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j] + 1, prev[j + 1] + 1, prev[j] + cost))
        prev = curr
    return prev[-1]


class ImageAnalyzer:
    def __init__(
        self,
        tamper_threshold: float = 0.60,
        ocr_confidence: float = 0.35,
        min_age: int = 18,
    ) -> None:
        self.tamper_threshold = tamper_threshold
        self.ocr_confidence = ocr_confidence
        self.min_age = min_age

    def analyze(self, image_bytes: bytes, username: str) -> AnalysisResult:
        result = AnalysisResult()
        result.image_hash = hashlib.sha256(image_bytes).hexdigest()

        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")

        # Layer 1 — Resolution
        w, h = img.size
        if w < 640 or h < 480:
            result.rejection_reason = f"Image too small ({w}×{h}). Minimum 640×480."
            result.flags.append("LOW_RESOLUTION")
            result.checks["resolution"] = False
            return result
        result.checks["resolution"] = True

        # Layer 2 — EXIF / Metadata
        result.metadata_score = self._check_metadata(image_bytes)
        result.checks["metadata"] = result.metadata_score < 0.5

        # Layer 3 — Error Level Analysis
        result.ela_score = self._ela(img)
        result.checks["ela"] = result.ela_score < 0.5

        # Layer 4 — Edge Coherence
        result.edge_score = self._edge_coherence(img)
        result.checks["edge_coherence"] = result.edge_score < 0.5

        # Layer 5 — Noise Consistency
        result.noise_score = self._noise_consistency(img)
        result.checks["noise"] = result.noise_score < 0.5

        # Layer 6 — Composite Tamper Gate
        composite = (
            result.ela_score * 0.35
            + result.edge_score * 0.25
            + result.noise_score * 0.25
            + result.metadata_score * 0.15
        )
        result.tamper_score = round(composite, 4)
        if composite > self.tamper_threshold:
            result.rejection_reason = (
                f"Image failed integrity checks (tamper score: {composite:.2f}, "
                f"threshold: {self.tamper_threshold})."
            )
            result.flags.append("TAMPER_DETECTED")
            result.checks["tamper_gate"] = False
            return result
        result.checks["tamper_gate"] = True

        # Layer 7 — Skin / Hand Presence
        skin_frac = self._skin_detection(img)
        result.skin_fraction = round(skin_frac, 4)
        if skin_frac < 0.015:
            result.rejection_reason = (
                "No hand detected holding the ID. "
                "Please hold your ID in your hand when taking the photo."
            )
            result.flags.append("NO_HAND_DETECTED")
            result.checks["hand_detection"] = False
            return result
        result.checks["hand_detection"] = True

        # Layer 8 — OCR + Username
        if not HAS_TESSERACT:
            result.flags.append("OCR_UNAVAILABLE")
            result.rejection_reason = "OCR engine not available on this server."
            result.checks["ocr"] = False
            return result

        ocr_text, confidence = self._ocr(img)
        result.ocr_confidence = round(confidence, 4)
        if confidence < self.ocr_confidence:
            result.rejection_reason = (
                f"Could not read text clearly (confidence: {confidence:.0%}). "
                "Try better lighting and a flatter angle."
            )
            result.flags.append("LOW_OCR_CONFIDENCE")
            result.checks["ocr"] = False
            return result
        result.checks["ocr"] = True

        uname_found = self._match_username(ocr_text, username)
        result.username_found = uname_found
        if not uname_found:
            result.rejection_reason = (
                f'Could not find your username "{username}" on the handwritten note. '
                "Make sure it's clearly written and visible."
            )
            result.flags.append("USERNAME_NOT_FOUND")
            result.checks["username"] = False
            return result
        result.checks["username"] = True

        # Layer 9 — Date Verification
        date_found = self._check_date(ocr_text)
        result.date_found = date_found
        if not date_found:
            today = date.today().strftime("%d/%m/%Y")
            result.rejection_reason = (
                f"Could not find today's date ({today}) on the handwritten note. "
                "Write it clearly next to your username."
            )
            result.flags.append("DATE_NOT_FOUND")
            result.checks["date"] = False
            return result
        result.checks["date"] = True

        # Layer 10 — Document Type + DOB + Age
        id_valid = self._check_id_type(ocr_text)
        result.id_type_valid = id_valid
        if not id_valid:
            result.rejection_reason = (
                "Could not identify a valid government-issued ID. "
                "Student IDs, membership cards, and gym cards are not accepted."
            )
            result.flags.append("INVALID_DOCUMENT_TYPE")
            result.checks["document_type"] = False
            return result
        result.checks["document_type"] = True

        dob = self._extract_dob(ocr_text)
        if dob:
            result.dob_extracted = dob.isoformat()
            today = date.today()
            age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
            result.age_detected = age
            if age < self.min_age:
                result.rejection_reason = f"Age detected ({age}) is below the minimum ({self.min_age})."
                result.flags.append("UNDERAGE")
                result.checks["age"] = False
                return result
            if age > 120 or age < 0:
                result.rejection_reason = f"Invalid age detected ({age})."
                result.flags.append("INVALID_AGE")
                result.checks["age"] = False
                return result
            result.checks["age"] = True
        else:
            result.flags.append("DOB_NOT_EXTRACTED")
            result.checks["age"] = None  # Could not determine

        # All layers passed
        result.passed = True
        return result

    # ── Layer Implementations ─────────────────────────────────────────

    def _check_metadata(self, raw: bytes) -> float:
        score = 0.0
        img = Image.open(io.BytesIO(raw))
        exif = img.getexif()
        if not exif:
            return 0.25  # Missing EXIF = possible screenshot

        sw = str(exif.get(305, "")).lower()  # Software tag
        for tag in EDITOR_TAGS:
            if tag in sw:
                score += 0.6
                break

        # DPI mismatch check
        x_res = exif.get(282)
        y_res = exif.get(283)
        if x_res and y_res and x_res != y_res:
            score += 0.2

        return min(score, 1.0)

    def _ela(self, img: Image.Image) -> float:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90)
        buf.seek(0)
        resaved = Image.open(buf).convert("RGB")

        orig_arr = np.array(img, dtype=np.float32)
        re_arr = np.array(resaved, dtype=np.float32)
        diff = np.abs(orig_arr - re_arr)

        gray_diff = diff.mean(axis=2)
        h, w = gray_diff.shape
        bh, bw = 32, 32
        blocks = []
        for y in range(0, h - bh + 1, bh):
            for x in range(0, w - bw + 1, bw):
                blocks.append(gray_diff[y : y + bh, x : x + bw].mean())

        if not blocks:
            return 0.0

        arr = np.array(blocks)
        mean_err = arr.mean()
        var_err = arr.var()

        # Normalize: high variance + high mean = edited
        norm_var = min(var_err / 50.0, 1.0)
        norm_mean = min(mean_err / 30.0, 1.0)
        return round(norm_var * 0.6 + norm_mean * 0.4, 4)

    def _edge_coherence(self, img: Image.Image) -> float:
        gray = img.convert("L")
        edges = gray.filter(ImageFilter.FIND_EDGES)
        edge_arr = np.array(edges, dtype=np.float32)

        h, w = edge_arr.shape
        bs = 48
        blocks = []
        for y in range(0, h - bs + 1, bs):
            for x in range(0, w - bs + 1, bs):
                blocks.append(edge_arr[y : y + bs, x : x + bs].mean())

        if not blocks:
            return 0.0

        arr = np.array(blocks)
        mean = arr.mean()
        if mean < 1e-6:
            return 0.0

        cv = arr.std() / mean
        baseline = 0.6
        return round(min(max(cv - baseline, 0) / 1.5, 1.0), 4)

    def _noise_consistency(self, img: Image.Image) -> float:
        gray = np.array(img.convert("L"), dtype=np.float32)
        smooth = ndimage.uniform_filter(gray, size=5)
        noise = gray - smooth

        h, w = noise.shape
        bs = 32
        local_vars = []
        for y in range(0, h - bs + 1, bs):
            for x in range(0, w - bs + 1, bs):
                local_vars.append(noise[y : y + bs, x : x + bs].var())

        if not local_vars:
            return 0.0

        arr = np.array(local_vars)
        mean_var = arr.mean()
        if mean_var < 1e-6:
            return 0.8  # Unnaturally uniform

        cv = arr.std() / mean_var
        # Real cameras: high CV (>2.0). AI-generated: low CV (<0.3).
        if cv > 2.0:
            return 0.0
        if cv < 0.3:
            return 0.9
        return round(1.0 - (cv / 2.0), 4)

    def _skin_detection(self, img: Image.Image) -> float:
        arr = np.array(img)
        # Convert RGB to HSV manually using Pillow
        hsv_img = img.convert("HSV")
        hsv = np.array(hsv_img)

        mask = np.zeros(hsv.shape[:2], dtype=bool)
        for (h_lo, s_lo, v_lo), (h_hi, s_hi, v_hi) in SKIN_RANGES:
            cur = (
                (hsv[:, :, 0] >= h_lo)
                & (hsv[:, :, 0] <= h_hi)
                & (hsv[:, :, 1] >= s_lo)
                & (hsv[:, :, 1] <= s_hi)
                & (hsv[:, :, 2] >= v_lo)
                & (hsv[:, :, 2] <= v_hi)
            )
            mask |= cur

        total = mask.size
        skin_pixels = mask.sum()
        fraction = skin_pixels / total

        # Cluster validation — penalize scattered false positives
        if fraction > 0.0:
            labeled, num_features = ndimage.label(mask)
            if num_features > 0:
                component_sizes = ndimage.sum(mask, labeled, range(1, num_features + 1))
                largest = max(component_sizes) / total
                if largest < 0.003:
                    fraction *= 0.3  # Scattered — likely wood / leather texture

        return fraction

    def _ocr(self, img: Image.Image) -> tuple[str, float]:
        if not HAS_TESSERACT:
            return "", 0.0
        # Try PSM 3 first, fall back to PSM 6
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config="--psm 3")
        confidences = [int(c) for c in data["conf"] if int(c) > 0]
        text = " ".join(w for w, c in zip(data["text"], data["conf"]) if int(c) > 0)

        if len(text.strip()) < 10:
            data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config="--psm 6")
            confidences = [int(c) for c in data["conf"] if int(c) > 0]
            text = " ".join(w for w, c in zip(data["text"], data["conf"]) if int(c) > 0)

        avg_conf = (sum(confidences) / len(confidences) / 100.0) if confidences else 0.0
        return text, avg_conf

    def _match_username(self, ocr_text: str, username: str) -> bool:
        text_lower = ocr_text.lower()
        uname_lower = username.lower()

        # Strategy 1: Exact substring
        if uname_lower in text_lower:
            return True

        # Strategy 2: OCR error substitution
        normalized = text_lower.translate(OCR_SUBS).lower()
        uname_norm = uname_lower.translate(OCR_SUBS).lower()
        if uname_norm in normalized:
            return True

        # Strategy 3: Levenshtein sliding window (for usernames >= 5 chars)
        if len(uname_lower) >= 5:
            words = text_lower.split()
            full_text = text_lower.replace(" ", "")
            tolerance = max(1, len(uname_lower) // 4)  # ~25% edit distance
            for i in range(len(full_text) - len(uname_lower) + 1):
                window = full_text[i : i + len(uname_lower)]
                if _levenshtein(window, uname_lower) <= tolerance:
                    return True

        return False

    def _check_date(self, ocr_text: str) -> bool:
        today = date.today()
        d, m, y = today.day, today.month, today.year
        sy = str(y)[2:]  # Short year

        months_long = [
            "", "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        ]
        months_short = [
            "", "jan", "feb", "mar", "apr", "may", "jun",
            "jul", "aug", "sep", "oct", "nov", "dec",
        ]

        text = ocr_text.lower()
        # Normalize separators
        text_norm = re.sub(r"[/.\-]", " ", text)

        # Build all format variants
        patterns = [
            f"{d:02d}/{m:02d}/{y}",
            f"{d}/{m}/{y}",
            f"{m:02d}/{d:02d}/{y}",
            f"{m}/{d}/{y}",
            f"{y}-{m:02d}-{d:02d}",
            f"{d:02d}.{m:02d}.{y}",
            f"{d}.{m}.{y}",
            f"{d:02d}-{m:02d}-{y}",
            f"{d}-{m}-{y}",
            # Short year
            f"{d:02d}/{m:02d}/{sy}",
            f"{d}/{m}/{sy}",
            f"{m:02d}/{d:02d}/{sy}",
            # Named months
            f"{months_long[m]} {d}, {y}",
            f"{d} {months_long[m]} {y}",
            f"{months_short[m]} {d}, {y}",
            f"{d} {months_short[m]} {y}",
            f"{months_long[m]} {d} {y}",
            f"{months_short[m]} {d} {y}",
            f"{d:02d} {months_long[m]} {y}",
            f"{d:02d} {months_short[m]} {y}",
        ]

        for pat in patterns:
            if pat.lower() in text.lower():
                return True
            # Also check with normalized separators
            pat_norm = re.sub(r"[/.\-]", " ", pat.lower())
            if pat_norm in text_norm:
                return True

        # Proximity fallback: day + month + year tokens near each other
        tokens = text_norm.split()
        day_strs = [str(d), f"{d:02d}"]
        month_strs = [str(m), f"{m:02d}", months_long[m], months_short[m]]
        year_strs = [str(y), sy]

        for i, t in enumerate(tokens):
            if t in day_strs:
                nearby = tokens[max(0, i - 3) : i + 4]
                has_month = any(tok in month_strs for tok in nearby)
                has_year = any(tok in year_strs for tok in nearby)
                if has_month and has_year:
                    return True

        return False

    def _check_id_type(self, ocr_text: str) -> bool:
        text_lower = ocr_text.lower()
        gov_hits = sum(1 for kw in GOV_KEYWORDS if kw in text_lower)
        invalid_hits = sum(1 for kw in INVALID_KEYWORDS if kw in text_lower)

        if invalid_hits >= 2:
            return False
        return gov_hits >= 2

    def _extract_dob(self, ocr_text: str) -> Optional[date]:
        text = ocr_text

        # Find DOB label region
        dob_labels = [
            r"date\s*of\s*birth", r"d\.?o\.?b\.?", r"born", r"geboortedatum",
            r"birth\s*date", r"fecha.*nacimiento", r"naissance",
        ]
        dob_region = text
        for pattern in dob_labels:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                # Take the 120 chars after the label
                dob_region = text[match.end() : match.end() + 120]
                break

        # Try date patterns
        date_patterns = [
            (r"(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})", "YMD"),
            (r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", "DMY"),
            (
                r"(\d{1,2})\s+(january|february|march|april|may|june|july|august|"
                r"september|october|november|december)\s+(\d{4})",
                "DMnY",
            ),
            (
                r"(january|february|march|april|may|june|july|august|"
                r"september|october|november|december)\s+(\d{1,2}),?\s+(\d{4})",
                "MnDY",
            ),
        ]

        month_map = {
            "january": 1, "february": 2, "march": 3, "april": 4,
            "may": 5, "june": 6, "july": 7, "august": 8,
            "september": 9, "october": 10, "november": 11, "december": 12,
        }

        current_year = date.today().year

        for pattern, fmt in date_patterns:
            match = re.search(pattern, dob_region, re.IGNORECASE)
            if not match:
                continue
            try:
                if fmt == "YMD":
                    y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
                elif fmt == "DMY":
                    d, m, y = int(match.group(1)), int(match.group(2)), int(match.group(3))
                elif fmt == "DMnY":
                    d = int(match.group(1))
                    m = month_map[match.group(2).lower()]
                    y = int(match.group(3))
                elif fmt == "MnDY":
                    m = month_map[match.group(1).lower()]
                    d = int(match.group(2))
                    y = int(match.group(3))
                else:
                    continue

                if 1920 <= y <= current_year - 5:
                    return date(y, m, d)
            except (ValueError, KeyError):
                continue

        return None
