import json
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
JSON_PATH = DATA_DIR / "pdf_extract" / "full_extraction.json"
OUT_PATH = DATA_DIR / "bmc_directory.json"
CONDENSED_OUT_PATH = DATA_DIR / "bmc_directory_condensed.json"

def clean_text(val):
    if val is None:
        return ""
    return re.sub(r'\s+', ' ', str(val)).strip()

def clean_row(row):
    return [clean_text(c) for c in row if c is not None and str(c).strip() != ""]

def extract_phones(text):
    if not text:
        return []
    text = clean_text(text)
    phones = []
    # Standard 10-digit mobile starting with 7, 8, 9
    mobiles = re.findall(r'\b[789]\d{9}\b', text)
    phones.extend(mobiles)
    # 8-digit landline starting with 2 or 3 or 6 (Mumbai landlines)
    landlines = re.findall(r'\b[236]\d{7}\b', text)
    phones.extend(landlines)
    # Ext numbers
    exts = re.findall(r'Ext\s*[-–]?\s*\d+', text, re.IGNORECASE)
    phones.extend(exts)
    # 022 prefixed numbers
    prefixed = re.findall(r'\b022\d{8}\b', text)
    phones.extend(prefixed)
    return sorted(list(set(phones)))

def extract_emails(text):
    if not text:
        return []
    emails = re.findall(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', text)
    return sorted(list(set(emails)))

# Ward Page Ranges mapping (1-indexed page numbers from PDF)
WARD_PAGE_RANGES = {
    "A": (77, 86),
    "B": (87, 93),
    "C": (94, 100),
    "D": (101, 109),
    "E": (110, 119),
    "F/South": (120, 129),
    "F/North": (130, 140),
    "G/South": (141, 149),
    "G/North": (150, 159),
    "H/East": (160, 166),
    "H/West": (167, 175),
    "K/East": (176, 184),
    "K/West": (185, 197),
    "P/South": (198, 206),
    "P/North": (207, 216),
    "R/South": (217, 236),
    "R/Central": (237, 248),
    "R/North": (249, 257),
    "L": (258, 267),
    "M/East": (268, 277),
    "M/West": (278, 288),
    "N": (289, 300),
    "S": (301, 308),
    "T": (309, 319)
}

def should_skip_row(row, header_keywords):
    row_str = " ".join([clean_text(c).upper() for c in row if c])
    if not row_str.strip():
        return True
    for kw in header_keywords:
        if kw in row_str:
            return True
    return False

def parse_pdf():
    print(f"Loading extraction from {JSON_PATH}...")
    with open(JSON_PATH, "r", encoding="utf-8") as f:
        pages = json.load(f)
    print(f"Loaded {len(pages)} pages.")

    db = {
        "metadata": {
            "source": "BMC Connect Diary 2025",
            "extracted_date": "2026-06-23",
            "total_records": 0
        },
        "control_rooms": [],
        "bmc_officers": [],
        "zonal_dmcs": [],
        "hospitals": [],
        "fire_brigade": [],
        "police": {
            "top_officers": [],
            "dcp_zones": [],
            "stations": []
        },
        "railways": {
            "officials": [],
            "stations": []
        },
        "best": {
            "officials": [],
            "depots": [],
            "control_rooms": []
        },
        "utilities": {
            "adani_electricity": [],
            "tata_power": [],
            "mahanagar_gas": [],
            "mtnl": [],
            "oil_companies": []
        },
        "wards": {},
        "government": {
            "maharashtra": [],
            "india": [],
            "ndma": []
        },
        "media": [],
        "emergency_support_functions": [],
        "disaster_management": {}
    }

    # Header keywords to skip in table rows
    SKIP_KEYWORDS = [
        "DESIGNATION", "NAME OF THE", "OFFICE CONTACT", "MOBILE NO", 
        "STATION OFFICER", "SR POLICE INSPECTOR", "TRAFFIC CHOWKIES", 
        "STATION MANAGER", "CARETAKER", "FACILITY", "IN CHARGE", 
        "NODAL OFFICER", "CONTACT PERSON", "CATERER", "RESIDENCE", 
        "LAND LINE", "TELEPHONE NOS", "OFFICE NO"
    ]

    # 1. Parse Wards
    for ward_name, (start_p, end_p) in WARD_PAGE_RANGES.items():
        print(f"Parsing Ward {ward_name} (Pages {start_p}-{end_p})...")
        ward_data = {
            "name": f"{ward_name} Ward",
            "address": "",
            "phone": "",
            "control_room": {"numbers": [], "mobile": ""},
            "mp": {},
            "mla": {},
            "dmc": {},
            "assistant_commissioner": {},
            "engineers": [],
            "health_officer": {},
            "complaint_officer": {},
            "encroachment_inspector": {},
            "fire_stations": [],
            "police_stations": [],
            "traffic_chowkies": [],
            "best_depots": [],
            "railway_stations": [],
            "best_substations": [],
            "mseb": [],
            "temporary_shelters": [],
            "health_facilities": {
                "municipal": [],
                "government": [],
                "private": [],
                "blood_banks": [],
                "ambulances": []
            },
            "ngos": [],
            "petrol_pumps": [],
            "food_packet_suppliers": [],
            "other_services": []
        }

        # First Page parsing (typically has Address, Control Room, MP, MLA, Top Officers)
        first_page_idx = start_p - 1
        first_page = pages[first_page_idx]
        text_lines = [l.strip() for l in first_page["text"].split("\n") if l.strip()]

        # Ward Address and Ward Phone
        address_parts = []
        ward_phone = ""
        address_done = False
        for line in text_lines[1:]:  # Skip "A Ward" or "B Ward" header
            if "Phone" in line or "Control Room" in line or "MEMBER" in line or "MP" in line or "MLA" in line or "WARD CONTROL" in line:
                address_done = True
                if "Phone" in line:
                    match = re.search(r'(?:Phone\s*No[s\.]*[-–]?\s*)([0-9,\s–\-]+)', line, re.IGNORECASE)
                    if match:
                        ward_phone = clean_text(match.group(1))
            if not address_done:
                address_parts.append(line)
        ward_data["address"] = ", ".join(address_parts)
        ward_data["phone"] = ward_phone

        # MP and MLA
        mp_info = {"name": "", "area": "", "office": "", "residence": "", "mobile": "", "email": ""}
        mla_info = {"name": "", "area": "", "office": "", "residence": "", "mobile": "", "email": ""}
        
        # Search tables on the first page
        for table in first_page["tables"]:
            if not table:
                continue
            headers = [clean_text(c).upper() for c in table[0] if c]
            if "MEMBER OF LEGISLATIVE PARLIAMENT" in "".join(headers) or "MP" in headers or "AREA" in headers:
                for row in table[1:]:
                    row_clean = clean_row(row)
                    if len(row_clean) >= 2:
                        name_candidate = row_clean[0]
                        if name_candidate and not any(x in name_candidate.upper() for x in ["NAME", "MEMBER", "MP"]):
                            mp_info["name"] = name_candidate
                            other_text = " ".join(row_clean[1:])
                            mp_info["mobile"] = ", ".join(extract_phones(other_text))
                            mp_info["email"] = ", ".join(extract_emails(other_text))
            elif "MEMBER OF LEGISLATIVE ASSEMBLY" in "".join(headers) or "MLA" in headers:
                for row in table[1:]:
                    row_clean = clean_row(row)
                    if len(row_clean) >= 2:
                        name_candidate = row_clean[0]
                        if name_candidate and not any(x in name_candidate.upper() for x in ["NAME", "MEMBER", "MLA"]):
                            mla_info["name"] = name_candidate
                            other_text = " ".join(row_clean[1:])
                            mla_info["mobile"] = ", ".join(extract_phones(other_text))
                            mla_info["email"] = ", ".join(extract_emails(other_text))

        # Fallback to text parsing for MP/MLA if tables empty
        if not mp_info["name"]:
            for i, line in enumerate(text_lines):
                if "PARLIAMENT (MP)" in line or "PARLIAMENT" in line:
                    if i + 2 < len(text_lines):
                        cand = text_lines[i+2]
                        if not any(x in cand.upper() for x in ["NAME", "AREA", "MEMBER", "MLA"]):
                            mp_info["name"] = cand
                            other_text = " ".join(text_lines[i+2:i+5])
                            mp_info["mobile"] = ", ".join(extract_phones(other_text))
                            mp_info["email"] = ", ".join(extract_emails(other_text))
                            break

        if not mla_info["name"]:
            for i, line in enumerate(text_lines):
                if "ASSEMBLY (MLA)" in line or "ASSEMBLY" in line:
                    if i + 1 < len(text_lines):
                        cand = text_lines[i+1]
                        if "Name" in cand and i + 2 < len(text_lines):
                            cand = text_lines[i+2]
                        if not any(x in cand.upper() for x in ["NAME", "AREA", "MEMBER", "MP"]):
                            mla_info["name"] = cand
                            other_text = " ".join(text_lines[i+2:i+5])
                            mla_info["mobile"] = ", ".join(extract_phones(other_text))
                            mla_info["email"] = ", ".join(extract_emails(other_text))
                            break

        ward_data["mp"] = mp_info
        ward_data["mla"] = mla_info

        # Ward Control Room
        control_room = {"numbers": [], "mobile": ""}
        for line in text_lines:
            if "WARD CONTROL ROOM" in line.upper():
                phones = extract_phones(line)
                mobiles = [p for p in phones if len(p) == 10]
                landlines = [p for p in phones if len(p) == 8]
                control_room["numbers"] = landlines
                if mobiles:
                    control_room["mobile"] = mobiles[0]
                break
        ward_data["control_room"] = control_room

        # Now parse all pages in the ward's range to find tables for other officers and facilities
        for page_idx in range(start_p - 1, end_p):
            page = pages[page_idx]
            page_text = page["text"]
            
            for table in page["tables"]:
                if not table or len(table) < 2:
                    continue
                
                # Form sample header string by combining first 3 rows
                header_sample = " ".join([clean_text(cell).upper() for row in table[:3] for cell in row if cell])
                
                if "DESIGNATION" in header_sample and ("NAME" in header_sample or "OFFICER" in header_sample):
                    # Administrative Officers
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) < 2 or should_skip_row(row_clean, SKIP_KEYWORDS):
                            continue
                        desig = row_clean[0]
                        name = row_clean[1]
                        other_cols_str = " ".join(row_clean[2:])
                        phones = extract_phones(other_cols_str)
                        emails = extract_emails(other_cols_str)
                        
                        officer_info = {
                            "name": name,
                            "office_numbers": [p for p in phones if len(p) == 8],
                            "mobile": ", ".join([p for p in phones if len(p) == 10]),
                            "email": ", ".join(emails)
                        }
                        
                        desig_upper = desig.upper()
                        if "DMC" in desig_upper or "DEPUTY MUNICIPAL COMMISSIONER" in desig_upper:
                            ward_data["dmc"] = {**officer_info, "designation": desig}
                        elif ("ASST" in desig_upper or "ASSISTANT" in desig_upper) and ("COMMISSIONER" in desig_upper or "COMM." in desig_upper):
                            ward_data["assistant_commissioner"] = {**officer_info, "designation": desig}
                        elif "MEDICAL OFFICER" in desig_upper or "M.O.H" in desig_upper:
                            ward_data["health_officer"] = {**officer_info, "designation": desig}
                        elif "COMPLAINT" in desig_upper:
                            ward_data["complaint_officer"] = {**officer_info, "designation": desig}
                        elif "ENCROACHMENT" in desig_upper:
                            ward_data["encroachment_inspector"] = {**officer_info, "designation": desig}
                        elif "ENGINEER" in desig_upper or "ENGG" in desig_upper or "A.E." in desig_upper or "E.E." in desig_upper:
                            ward_data["engineers"].append({**officer_info, "designation": desig})
                
                elif "STATION OFFICER" in header_sample or ("FIRE" in header_sample and "STATION" in header_sample):
                    # Fire Stations
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["fire_stations"].append({
                                "name": row_clean[0],
                                "station_officer": row_clean[1] if len(row_clean) > 1 else "",
                                "station_number": row_clean[2] if len(row_clean) > 2 else "",
                                "mobile": row_clean[3] if len(row_clean) > 3 else ""
                            })
                
                elif "POLICE STATION" in header_sample or "SR POLICE INSPECTOR" in header_sample or ("POLICE" in header_sample and "MOBILE" in header_sample):
                    # Police Stations
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) < 2 or should_skip_row(row_clean, SKIP_KEYWORDS):
                            continue
                        ward_data["police_stations"].append({
                            "name": row_clean[0],
                            "officer_in_charge": row_clean[1] if len(row_clean) > 1 else "",
                            "office_number": row_clean[2] if len(row_clean) > 2 else "",
                            "mobile": row_clean[3] if len(row_clean) > 3 else ""
                        })
                
                elif "TRAFFIC" in header_sample or "CHOWKIES" in header_sample or "CHOWKY" in header_sample:
                    # Traffic Chowkies
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["traffic_chowkies"].append({
                                "location": row_clean[0],
                                "officer_in_charge": row_clean[1] if len(row_clean) > 1 else "",
                                "office_number": row_clean[2] if len(row_clean) > 2 else "",
                                "mobile": row_clean[3] if len(row_clean) > 3 else ""
                            })
                
                elif "BEST DEPOTS" in header_sample or "BEST DEPOT" in header_sample:
                    # BEST Depots
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["best_depots"].append({
                                "name": row_clean[0],
                                "manager": row_clean[1] if len(row_clean) > 1 else "",
                                "telephone": row_clean[2] if len(row_clean) > 2 else "",
                                "mobile": row_clean[3] if len(row_clean) > 3 else ""
                            })
                
                elif "RAILWAY STATIONS" in header_sample or "RAILWAY STATION" in header_sample or "STATION MANAGER" in header_sample:
                    # Railway Stations
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 3 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["railway_stations"].append({
                                "name": row_clean[0],
                                "division": row_clean[1] if len(row_clean) > 1 else "",
                                "station_manager": row_clean[2] if len(row_clean) > 2 else "",
                                "office": row_clean[3] if len(row_clean) > 3 else "",
                                "mobile": row_clean[4] if len(row_clean) > 4 else ""
                            })
                
                elif "BEST SUB STATION" in header_sample or "BEST SUBSTATION" in header_sample:
                    # BEST Sub Stations
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["best_substations"].append({
                                "location": row_clean[0],
                                "office": row_clean[1] if len(row_clean) > 1 else "",
                                "mobile": row_clean[2] if len(row_clean) > 2 else ""
                            })
                
                elif "TEMPORARY SHELTER" in header_sample or "SHELTERS" in header_sample or "CARETAKER" in header_sample:
                    # Temporary Shelters
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["temporary_shelters"].append({
                                "location": row_clean[0],
                                "details": row_clean[1] if len(row_clean) > 1 else "",
                                "caretaker": row_clean[2] if len(row_clean) > 2 else "",
                                "mobile": row_clean[3] if len(row_clean) > 3 else ""
                            })
                
                elif "HEALTH" in header_sample or "HOSPITAL" in header_sample or "DISPENSARIES" in header_sample or "CLINIC" in header_sample or "BLOOD BANK" in header_sample or "FACILITY" in header_sample:
                    # Health Facilities
                    facility_type = "municipal"
                    if "GOVERNMENT" in page_text.upper():
                        facility_type = "government"
                    if "PRIVATE" in page_text.upper():
                        facility_type = "private"
                    
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 3 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            fac_data = {
                                "facility": row_clean[0],
                                "location": row_clean[1] if len(row_clean) > 1 else "",
                                "in_charge": row_clean[2] if len(row_clean) > 2 else "",
                                "office": row_clean[3] if len(row_clean) > 3 else "",
                                "mobile": row_clean[4] if len(row_clean) > 4 else ""
                            }
                            if "BLOOD" in fac_data["facility"].upper() or "BLOOD" in fac_data["location"].upper():
                                ward_data["health_facilities"]["blood_banks"].append(fac_data)
                            elif "AMBULANCE" in fac_data["facility"].upper() or "AMBULANCE" in fac_data["location"].upper():
                                ward_data["health_facilities"]["ambulances"].append(fac_data)
                            else:
                                ward_data["health_facilities"][facility_type].append(fac_data)
                
                elif "MSEB" in header_sample or "MAHAVITARAN" in header_sample:
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["mseb"].append({
                                "location": row_clean[0],
                                "office": row_clean[1] if len(row_clean) > 1 else "",
                                "mobile": row_clean[2] if len(row_clean) > 2 else ""
                            })
                
                elif "PETROL" in header_sample or "PETROL PUMP" in header_sample:
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["petrol_pumps"].append({
                                "name_address": row_clean[0],
                                "person_in_charge": row_clean[1] if len(row_clean) > 1 else "",
                                "office": row_clean[2] if len(row_clean) > 2 else "",
                                "mobile": row_clean[3] if len(row_clean) > 3 else ""
                            })
                
                elif "FOOD PACKET" in header_sample or "CATERER" in header_sample:
                    for row in table[1:]:
                        row_clean = clean_row(row)
                        if len(row_clean) >= 2 and not should_skip_row(row_clean, SKIP_KEYWORDS):
                            ward_data["food_packet_suppliers"].append({
                                "caterer": row_clean[0],
                                "address": row_clean[1] if len(row_clean) > 1 else "",
                                "capacity": row_clean[2] if len(row_clean) > 2 else "",
                                "office": row_clean[3] if len(row_clean) > 3 else "",
                                "mobile": row_clean[4] if len(row_clean) > 4 else ""
                            })

        ward_data["engineers"] = [e for e in ward_data["engineers"] if e["name"]]
        db["wards"][ward_name] = ward_data

    # 2. Parse General Control Rooms (Pages 7 to 23)
    print("Parsing General Control Rooms (Pages 7-23)...")
    for page_idx in range(6, 23):
        page = pages[page_idx]
        for table in page["tables"]:
            if not table or len(table) < 2:
                continue
            header_sample = " ".join([clean_text(c).upper() for row in table[:3] for c in row if c])
            if "CONTACT" in header_sample or "MOBILE" in header_sample or "OFFICE" in header_sample or "NAME" in header_sample:
                for row in table[1:]:
                    row_clean = clean_row(row)
                    if len(row_clean) < 2 or should_skip_row(row_clean, SKIP_KEYWORDS):
                        continue
                    dept = row_clean[0]
                    if not dept or any(x in dept.upper() for x in ["NAME", "DESIGNATION", "OFFICE", "CONTACT"]):
                        continue
                    
                    row_str = " ".join(row_clean[1:])
                    phones = extract_phones(row_str)
                    emails = extract_emails(row_str)
                    
                    db["control_rooms"].append({
                        "department": dept,
                        "organization": "BMC" if page_idx <= 8 else ("Government of Maharashtra" if page_idx == 9 else "Others"),
                        "numbers": [p for p in phones if len(p) == 8],
                        "mobile": [p for p in phones if len(p) == 10],
                        "email": emails[0] if emails else "",
                        "location": row_clean[1] if len(row_clean) > 1 else ""
                    })

    # 3. Parse Hospitals (Pages 32 to 34)
    print("Parsing Municipal Hospitals (Pages 32-34)...")
    for page_idx in range(31, 34):
        page = pages[page_idx]
        for table in page["tables"]:
            if not table or len(table) < 2:
                continue
            header_sample = " ".join([clean_text(c).upper() for row in table[:3] for c in row if c])
            if "DEAN" in header_sample or "HOSPITAL" in header_sample or "MEDICAL" in header_sample or "OFFICE" in header_sample:
                for row in table[1:]:
                    row_clean = clean_row(row)
                    if len(row_clean) < 2 or should_skip_row(row_clean, SKIP_KEYWORDS):
                        continue
                    name_cand = row_clean[0]
                    if not name_cand or any(x in name_cand.upper() for x in ["NAME", "DESIGNATION", "OFFICE"]):
                        continue
                    row_str = " ".join(row_clean[1:])
                    phones = extract_phones(row_str)
                    emails = extract_emails(row_str)
                    
                    db["hospitals"].append({
                        "name": name_cand,
                        "in_charge": row_clean[1] if len(row_clean) > 1 else "",
                        "office_numbers": [p for p in phones if len(p) == 8],
                        "mobile": [p for p in phones if len(p) == 10],
                        "email": emails[0] if emails else ""
                    })

    # 4. Parse Fire Brigade (Pages 35 to 37)
    print("Parsing Fire Brigade (Pages 35-37)...")
    for page_idx in range(34, 37):
        page = pages[page_idx]
        for table in page["tables"]:
            if not table or len(table) < 2:
                continue
            for row in table[1:]:
                row_clean = clean_row(row)
                if len(row_clean) < 2 or should_skip_row(row_clean, SKIP_KEYWORDS):
                    continue
                name_cand = row_clean[0]
                if not name_cand or any(x in name_cand.upper() for x in ["NAME", "DESIGNATION", "OFFICE"]):
                    continue
                row_str = " ".join(row_clean[1:])
                phones = extract_phones(row_str)
                emails = extract_emails(row_str)
                
                db["fire_brigade"].append({
                    "name": name_cand,
                    "designation": row_clean[1] if len(row_clean) > 1 else "",
                    "office_numbers": [p for p in phones if len(p) == 8],
                    "mobile": [p for p in phones if len(p) == 10],
                    "email": emails[0] if emails else ""
                })

    # 5. Parse Top BMC Leadership (Pages 24 to 25)
    print("Parsing Top BMC Leadership & DMCs (Pages 24-25)...")
    for page_idx in range(23, 25):
        page = pages[page_idx]
        for table in page["tables"]:
            if not table or len(table) < 2:
                continue
            for row in table[1:]:
                row_clean = clean_row(row)
                if len(row_clean) < 2 or should_skip_row(row_clean, SKIP_KEYWORDS):
                    continue
                name_cand = row_clean[0]
                if not name_cand or any(x in name_cand.upper() for x in ["NAME", "DESIGNATION", "OFFICE"]):
                    continue
                row_str = " ".join(row_clean[1:])
                phones = extract_phones(row_str)
                emails = extract_emails(row_str)
                
                officer = {
                    "name": name_cand,
                    "designation": row_clean[1] if len(row_clean) > 1 else "",
                    "office_numbers": [p for p in phones if len(p) == 8],
                    "mobile": [p for p in phones if len(p) == 10],
                    "email": emails[0] if emails else ""
                }
                
                if "DMC" in officer["designation"].upper() or "ZONAL" in officer["designation"].upper() or "ZONE" in officer["designation"].upper():
                    db["zonal_dmcs"].append(officer)
                else:
                    db["bmc_officers"].append(officer)

    # Calculate total records
    total = len(db["control_rooms"]) + len(db["bmc_officers"]) + len(db["zonal_dmcs"]) + len(db["hospitals"]) + len(db["fire_brigade"])
    for w in db["wards"].values():
        total += len(w["engineers"]) + len(w["fire_stations"]) + len(w["police_stations"]) + len(w["traffic_chowkies"]) + len(w["best_depots"]) + len(w["railway_stations"]) + len(w["temporary_shelters"])
    db["metadata"]["total_records"] = total

    print(f"Extraction complete! Total structured records: {total}")
    print(f"Writing to {OUT_PATH}...")
    
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    print("Database built successfully!")

    # Build condensed database
    print("Building condensed database...")
    condensed = {
        "metadata": {
            "source": "BMC Connect Diary 2025 (Condensed)",
            "total_wards": len(db["wards"])
        },
        "general_emergency_numbers": {
            "disaster_control": ["1916", "22620251", "22694725", "22694727", "9833806409"],
            "fire_brigade": ["101", "23083239", "23001392", "9820702531"],
            "police_control": ["100", "22633319", "22623054", "22621855"],
            "traffic_control": ["24937755", "24937747", "24940303"],
            "ambulance_helpline": ["108", "102"],
            "gas_leak_emergency": ["1916", "22620251", "1800224344"]
        },
        "wards": {}
    }

    for w_name, w_data in db["wards"].items():
        cond_ward = {
            "name": w_data["name"],
            "phone": w_data["phone"],
            "control_room": w_data["control_room"],
            "ac": {
                "name": w_data["assistant_commissioner"].get("name", ""),
                "mobile": w_data["assistant_commissioner"].get("mobile", ""),
                "office": ", ".join(w_data["assistant_commissioner"].get("office_numbers", []))
            },
            "dmc": {
                "name": w_data["dmc"].get("name", ""),
                "mobile": w_data["dmc"].get("mobile", "")
            },
            "fire_stations": [
                {"name": fs["name"], "mobile": fs["mobile"], "phone": fs["station_number"]}
                for fs in w_data["fire_stations"]
            ],
            "police_stations": [
                {"name": ps["name"], "mobile": ps["mobile"], "phone": ps["office_number"]}
                for ps in w_data["police_stations"]
            ]
        }
        condensed["wards"][w_name] = cond_ward

    with CONDENSED_OUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(condensed, f, ensure_ascii=False, indent=2)
    print(f"Condensed database built successfully at {CONDENSED_OUT_PATH}")

if __name__ == "__main__":
    parse_pdf()
