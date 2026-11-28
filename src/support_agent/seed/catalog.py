"""The Quillmoor product catalog (invented products, no real brands)."""

from __future__ import annotations

from decimal import Decimal

from support_agent.contracts.commerce import Product

# (sku, name, category, price, final_sale)
_ROWS: list[tuple[str, str, str, str, bool]] = [
    # kitchen
    ("QM-KIT-001", "Cast Iron Skillet, 10 in", "kitchen", "49.00", False),
    ("QM-KIT-002", "Carbon Steel Wok", "kitchen", "65.00", False),
    ("QM-KIT-003", "Enameled Dutch Oven, 5 qt", "kitchen", "139.00", False),
    ("QM-KIT-004", "Acacia Serving Board", "kitchen", "27.95", False),
    ("QM-KIT-005", "Ceramic Dinner Plates, Set of 4", "kitchen", "72.00", False),
    ("QM-KIT-006", "Glass Storage Jars, Set of 3", "kitchen", "32.00", False),
    ("QM-KIT-007", "Stoneware Mug Set of 4", "kitchen", "44.00", False),
    ("QM-KIT-008", "Walnut Utensil Set", "kitchen", "36.50", False),
    ("QM-KIT-009", "Copper Measuring Cups", "kitchen", "29.00", False),
    ("QM-KIT-010", "Clearance Linen Apron", "kitchen", "14.99", True),
    ("QM-KIT-011", "Clearance Herb Scissors", "kitchen", "9.99", True),
    # home
    ("QM-HOM-001", "Linen Curtain Panel", "home", "58.00", False),
    ("QM-HOM-002", "Woven Storage Basket", "home", "54.10", False),
    ("QM-HOM-003", "Oak Wall Shelf", "home", "88.00", False),
    ("QM-HOM-004", "Wool Throw Pillow", "home", "39.00", False),
    ("QM-HOM-005", "Hand-Tufted Area Rug, 5x8", "home", "349.00", False),
    ("QM-HOM-006", "Jute Doormat", "home", "29.00", False),
    ("QM-HOM-007", "Round Wall Mirror", "home", "119.00", False),
    ("QM-HOM-008", "Ceramic Planter, Large", "home", "46.00", False),
    ("QM-HOM-009", "Clearance Ceramic Vase", "home", "19.99", True),
    ("QM-HOM-010", "Clearance Candle Trio", "home", "12.99", True),
    # bedding
    ("QM-BED-001", "Linen Duvet Cover, Queen", "bedding", "129.00", False),
    ("QM-BED-002", "Percale Sheet Set, King", "bedding", "149.00", False),
    ("QM-BED-003", "Down-Alternative Pillow", "bedding", "42.00", False),
    ("QM-BED-004", "Waffle Weave Throw", "bedding", "68.00", False),
    ("QM-BED-005", "Merino Wool Blanket", "bedding", "189.00", False),
    ("QM-BED-006", "Cotton Quilt, Full", "bedding", "112.00", False),
    ("QM-BED-007", "Clearance Pillowcase Pair", "bedding", "11.99", True),
    # lighting
    ("QM-LGT-001", "Ceramic Table Lamp", "lighting", "85.00", False),
    ("QM-LGT-002", "Brass Table Lamp", "lighting", "60.00", False),
    ("QM-LGT-003", "Arc Floor Lamp", "lighting", "215.00", False),
    ("QM-LGT-004", "Rattan Pendant Light", "lighting", "98.00", False),
    ("QM-LGT-005", "Paper Pendant Shade", "lighting", "45.00", False),
    ("QM-LGT-006", "Clearance String Lights", "lighting", "16.99", True),
    # outdoor
    ("QM-OUT-001", "Teak Folding Lounge Chair", "outdoor", "420.00", False),
    ("QM-OUT-002", "Outdoor Dining Table, Acacia", "outdoor", "649.00", False),
    ("QM-OUT-003", "Woven Hammock", "outdoor", "135.00", False),
    ("QM-OUT-004", "Cedar Planter Box", "outdoor", "89.00", False),
    ("QM-OUT-005", "Galvanized Watering Can", "outdoor", "34.00", False),
    ("QM-OUT-006", "Outdoor Cushion Set", "outdoor", "96.00", False),
    ("QM-OUT-007", "Fire Pit Cover", "outdoor", "48.00", False),
    ("QM-OUT-008", "Clearance Garden Gloves", "outdoor", "8.99", True),
    # Quillmoor-brand electronics and appliances (2-year warranty)
    ("QM-ELE-001", "Quillmoor Electric Kettle", "electronics", "79.00", False),
    ("QM-ELE-002", "Quillmoor Bluetooth Speaker", "electronics", "129.00", False),
    ("QM-ELE-003", "Quillmoor Pour-Over Coffee Maker", "electronics", "99.00", False),
    ("QM-ELE-004", "Quillmoor Smart Plug, 2-Pack", "electronics", "34.00", False),
    ("QM-ELE-005", "Quillmoor Air Purifier", "electronics", "229.00", False),
    ("QM-ELE-006", "Quillmoor Hand Blender", "electronics", "59.00", False),
    ("QM-ELE-007", "Quillmoor LED Desk Lamp", "electronics", "74.00", False),
    ("QM-ELE-008", "Quillmoor Toaster, 2-Slice", "electronics", "89.00", False),
    ("QM-ELE-009", "Quillmoor Rice Cooker", "electronics", "119.00", False),
    ("QM-ELE-010", "Quillmoor Space Heater", "electronics", "149.00", False),
    # more home basics to reach 60
    ("QM-HOM-011", "Bamboo Bath Mat", "home", "31.00", False),
    ("QM-HOM-012", "Turkish Cotton Towel Set", "home", "78.00", False),
    ("QM-HOM-013", "Marble Coaster Set", "home", "26.00", False),
    ("QM-KIT-012", "Stainless Mixing Bowls", "kitchen", "38.00", False),
    ("QM-KIT-013", "Olive Wood Salad Servers", "kitchen", "24.00", False),
    ("QM-BED-008", "Silk Sleep Mask", "bedding", "22.00", False),
    ("QM-OUT-009", "Picnic Blanket", "outdoor", "52.00", False),
    ("QM-LGT-007", "Solar Path Lights, Set of 6", "lighting", "64.00", False),
]


def products() -> list[Product]:
    out: list[Product] = []
    for sku, name, category, price, final_sale in _ROWS:
        brand = category == "electronics"
        out.append(
            Product(
                sku=sku,
                name=name,
                category=category,
                price=Decimal(price),
                final_sale=final_sale,
                warranty_months=24 if brand else 12,
                quillmoor_brand=brand,
            )
        )
    return out


def product_index() -> dict[str, Product]:
    return {p.sku: p for p in products()}
