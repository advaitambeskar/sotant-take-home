"""Load fictional biogas-plant suppliers with commercial profiles into the vendor rolodex.

Run `python -m backend.seed_demo_vendors` (or `docker compose exec backend python -m backend.seed_demo_vendors`).
Seeding is idempotent: contacts are keyed by email, and profiles from this seed never overwrite manual edits.
A few rows are deliberately incomplete or conflicting so the demo shows disqualification and unknown values:
Northgate Cast Pumps offers cast iron only, Ridgeway Instruments has no ATEX certification, Fenland Slurry
Handling has no price, and Caledonian Power Systems quotes price on application with no stated warranty.
"""
import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from backend import vendor_store
from backend.vendor_source import DriveSource
from backend.vendor_store import ExtraField, ImportContact

SOURCE = DriveSource(url="https://example.invalid/demo-vendors", file_id="demo-seed", resource_key=None)
SHEET = "Demo vendors"
HEADERS = ("Products", "Certifications", "Price range", "Warranty", "Lead time", "Region")
DEMO_ROW = ("Demo Pump Works", "Demo vendor", "Pump equipment",
            "Progressive cavity pumps for slurry and digestate; 316 stainless steel wetted parts",
            "ISO 9001; ATEX Zone 1", "GBP 12,500 - 18,500", "24 months", "6 weeks", "Demo")

# company, contact, category, then one value per HEADERS entry ("" = unknown)
VENDORS = (
    ("Severn Pump Systems", "Hannah Price", "Pump equipment",
     "Progressive cavity pumps for digestate and slurry; 316 stainless steel wetted parts",
     "ISO 9001; ATEX Zone 1", "GBP 14,000 - 22,000", "24 months", "6-8 weeks", "West Midlands, UK"),
    ("Mercia Rotary Pumps", "Owen Clarke", "Pump equipment",
     "Rotary lobe pumps for high-solids slurry; inline macerators",
     "ISO 9001; ISO 14001", "GBP 11,500 - 17,000", "18 months", "5 weeks", "Staffordshire, UK"),
    ("Northgate Cast Pumps", "Ruth Bailey", "Pump equipment",
     "Centrifugal and progressive cavity pumps; cast iron casings only, no stainless steel options",
     "ISO 9001", "GBP 8,000 - 12,000", "12 months", "4 weeks", "Yorkshire, UK"),
    ("Fenland Slurry Handling", "Tom Barker", "Pump equipment",
     "Slurry pumps, chopper pumps and feed systems for anaerobic digestion",
     "ISO 9001", "", "24 months", "10 weeks", "Cambridgeshire, UK"),
    ("Tamar Process Pumps", "Leah Morgan", "Pump equipment",
     "Eccentric screw pumps and dosing pumps; duplex and 316 stainless steel",
     "ISO 9001; ATEX", "EUR 15,000 - 24,000", "36 months", "12 weeks", "Rotterdam, NL"),
    ("Avon Fluid Engineering", "Rachel Moss", "Pump equipment",
     "Progressive cavity and rotary lobe pumps; 316 stainless steel; spares and service",
     "ISO 9001; ATEX Zone 1; ISO 14001", "GBP 13,000 - 19,500", "24 months", "7 weeks", "Bristol, UK"),
    ("Dale Agitation", "Priya Nair", "Mixers and agitators",
     "Submersible and top-entry digester mixers", "ISO 9001; ATEX Zone 1", "GBP 9,000 - 16,000",
     "24 months", "8 weeks", "Lancashire, UK"),
    ("Cotswold Mixing Engineering", "James Hart", "Mixers and agitators",
     "Paddle and long-shaft agitators for digesters", "ISO 9001", "GBP 12,000 - 20,000", "", "6 weeks",
     "Gloucestershire, UK"),
    ("Brigantes Process Mixers", "Sara Kelly", "Mixers and agitators",
     "Propeller mixers and gas mixing systems", "ISO 9001; ISO 45001", "GBP 7,500 - 11,000", "12 months",
     "4-6 weeks", "Northumberland, UK"),
    ("Wessex Valve Company", "Daniel Fry", "Valves",
     "Knife gate valves, non return valves and pressure relief valves for biogas", "ISO 9001; PED; ATEX",
     "GBP 600 - 2,400", "24 months", "3 weeks", "Dorset, UK"),
    ("Humber Flow Control", "Megan Ward", "Valves",
     "Butterfly, actuated and pinch valves for slurry", "ISO 9001", "GBP 450 - 3,000", "12 months",
     "2-3 weeks", "Hull, UK"),
    ("Pennine Safety Valves", "Chris Lowe", "Valves",
     "Pressure and vacuum relief valves and flame arresters for digesters", "ISO 9001; ATEX; PED",
     "GBP 1,800 - 5,500", "36 months", "6 weeks", "Derbyshire, UK"),
    ("Clearsight Gas Analytics", "Amira Hussain", "Gas analysis",
     "Continuous biogas analysers for CH4, CO2, H2S and O2", "ISO 9001; ATEX Zone 1; MCERTS",
     "GBP 18,000 - 32,000", "24 months", "8 weeks", "Oxfordshire, UK"),
    ("Ridgeway Instruments", "Paul Dixon", "Gas analysis",
     "Portable and fixed biogas analysers", "ISO 9001", "GBP 6,000 - 14,000", "12 months", "3 weeks",
     "Berkshire, UK"),
    ("Lindum Controls", "Fiona Grant", "Instrumentation and controls",
     "Flow meters, level sensors and SCADA integration for AD plants", "ISO 9001; ATEX", "GBP 2,000 - 9,000",
     "24 months", "4 weeks", "Lincolnshire, UK"),
    ("Thameside CHP", "Robert Ellis", "CHP units",
     "Biogas CHP engines from 250 kW to 2 MW with service contracts", "ISO 9001; ISO 14001; G99",
     "GBP 280,000 - 1,200,000", "24 months", "20 weeks", "Essex, UK"),
    ("Caledonian Power Systems", "Isla Murray", "CHP units",
     "Containerised gas engine CHP for biogas", "ISO 9001; G99", "Price on application", "", "26 weeks",
     "Glasgow, UK"),
    ("Vale Tank Fabrication", "Gareth Owen", "Tanks and digesters",
     "Glass-fused-to-steel digester and storage tanks with roofs", "ISO 9001; EN 1090",
     "GBP 150,000 - 600,000", "60 months", "16 weeks", "Powys, UK"),
    ("Anglia Concrete Structures", "Lucy Shaw", "Tanks and digesters",
     "Precast concrete digester tanks", "ISO 9001", "GBP 120,000 - 450,000", "10 years", "24 weeks",
     "Norfolk, UK"),
    ("Solent Membrane Systems", "Ben Carter", "Gas storage",
     "Double-membrane gas holders and digester roofs", "ISO 9001; ATEX", "GBP 40,000 - 140,000", "60 months",
     "12 weeks", "Hampshire, UK"),
    ("Calder Thermal", "Nina Patel", "Heat exchangers",
     "Tube-in-tube and plate heat exchangers for sludge heating", "ISO 9001; PED", "GBP 15,000 - 45,000",
     "24 months", "10 weeks", "West Yorkshire, UK"),
    ("Medway Heat Transfer", "Kieran Doyle", "Heat exchangers",
     "Plate and frame heat exchangers and digester heating loops", "ISO 9001", "GBP 9,000 - 30,000",
     "18 months", "8 weeks", "Kent, UK"),
    ("Beacon Flare Systems", "Holly Reid", "Flares",
     "Enclosed and open biogas flares with ignition systems", "ISO 9001; ATEX; CE", "GBP 35,000 - 90,000",
     "24 months", "14 weeks", "Cumbria, UK"),
    ("Purewell Gas Treatment", "Victor Osei", "Gas treatment",
     "Biological and iron-oxide H2S scrubbers and activated carbon filters", "ISO 9001; ATEX",
     "GBP 45,000 - 160,000", "24 months", "16 weeks", "Cheshire, UK"),
    ("Arden Biogas Upgrading", "Grace Lin", "Gas treatment",
     "Membrane upgrading of biogas to biomethane and gas drying", "ISO 9001; ISO 14001; ATEX",
     "GBP 400,000 - 1,500,000", "36 months", "30 weeks", "Warwickshire, UK"),
    ("Trent Electrical Panels", "Mark Hughes", "Electrical",
     "Motor control centres, variable frequency drives and ATEX panels", "ISO 9001; ATEX",
     "GBP 5,000 - 60,000", "24 months", "6-8 weeks", "Nottinghamshire, UK"),
    ("Downs Feed Systems", "Ella Brooks", "Feed systems",
     "Solid feed hoppers, screw conveyors and macerators", "ISO 9001", "GBP 30,000 - 85,000", "24 months",
     "12 weeks", "Sussex, UK"),
    ("Weald Separation", "Harry Lane", "Separators",
     "Screw press separators for digestate", "ISO 9001; CE", "GBP 25,000 - 60,000", "12 months", "9 weeks",
     "Kent, UK"),
    ("Mersey Process Pipework", "Joanne Kerr", "Pipework",
     "Stainless steel and HDPE process pipework with installation", "ISO 9001; EN 1090",
     "GBP 50 - 400 per metre", "12 months", "4 weeks", "Liverpool, UK"),
)


def slug(company: str) -> str:
    return "".join(character for character in company.casefold() if character.isalnum())


def contacts(demo_email: str | None) -> list[ImportContact]:
    rows = [(row, f"{row[1].split()[0].casefold()}@{slug(row[0])}.example.invalid") for row in VENDORS]
    if demo_email:
        rows.append((DEMO_ROW, demo_email.strip()))
    return [
        ImportContact(
            name=contact, company_name=company, contact_email=email, email_key=email.casefold(), category=category,
            extra_fields=[ExtraField(column=index + 5, header=header, value=value)
                          for index, (header, value) in enumerate(zip(HEADERS, values, strict=True)) if value],
            source_row=number + 2,
        )
        for number, ((company, contact, category, *values), email) in enumerate(rows)
    ]


def seed(database_url: str, demo_email: str | None = None) -> tuple[int, int]:
    """Insert the demo contacts and their profiles. Returns (contacts added, profiles saved)."""
    vendor_store.initialize(database_url)
    added = vendor_store.insert_contacts(database_url, SOURCE, SHEET, contacts(demo_email))
    return added, vendor_store.sync_profiles(database_url, SOURCE.file_id, source="seed")


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--demo-email", default=os.getenv("DEMO_VENDOR_EMAIL", "").strip() or None,
                        help="Also add Demo Pump Works at this address (defaults to DEMO_VENDOR_EMAIL).")
    arguments = parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise SystemExit("Set DATABASE_URL to seed demo vendors.")
    added, profiles = seed(database_url, arguments.demo_email)
    print(f"Added {added} demo vendors and saved {profiles} profiles.")


if __name__ == "__main__":
    main()
