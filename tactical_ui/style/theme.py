"""RadarsMonitor Design Tokens v7 — no top bar, fixed content height."""
BG="#030A11"; BG_PANEL="#060E18"; BG_CARD="#091420"
TEAL="#00BCD4"; TEAL_DIM="#003845"
GREEN="#00D97A"; GREEN_DIM="#002D1A"
AMBER="#EDA800"; AMBER_DIM="#322400"
RED="#E8193C"; RED_DIM="#300010"
PURPLE="#6E28E0"; PURPLE_DIM="#180844"
TEXT_PRI="#B8D5E8"; TEXT_SEC="#5F7F96"; TEXT_DIM="#2B4150"
BORDER="#0C1E2C"; BORDER_LIT="#16303E"

CORNER_COLORS=[TEAL, GREEN, AMBER, PURPLE]
CORNER_NAMES=["FL","FR","RL","RR"]
CORNER_FULL=["Front-Left","Front-Right","Rear-Left","Rear-Right"]
INST_NAMES=["FL-A","FL-B","FR-A","FR-B","RL-A","RL-B","RR-A","RR-B"]
INST_FULL=["Front-Left A","Front-Left B","Front-Right A","Front-Right B",
           "Rear-Left A","Rear-Left B","Rear-Right A","Rear-Right B"]

FONT_MONO="Monospace"; FONT_UI="Sans Serif"
FONT_HERO=22; FONT_LARGE=15; FONT_MED=13; FONT_BODY=12; FONT_SMALL=11; FONT_TINY=10

SCREEN_W=1024; SCREEN_H=768
# NO top bar. ONE bottom bar. Content fills everything else.
BAR_H=56
CONTENT_H=SCREEN_H-BAR_H   # 712 — NEVER changes

# Camera specs from RP-FC465T datasheet
DAY_CAM_FOV_DEG=65.0   # 5MP day cam, 4mm lens
IR_CAM_FOV_DEG=48.0    # Thermal, 9.1mm lens
RADAR_FOV_DEG=75.0     # AWR1843
RADAR_AZ_OFFSETS=[-10.0,10.0]
CORNER_AZ=[-45.0,45.0,-135.0,135.0]
CORNER_POS=[(-1.1,2.75),(1.1,2.75),(-1.1,-2.75),(1.1,-2.75)]
VEH_W=2.2; VEH_H=5.5

def installment_corner(idx): return idx//2
def installment_label(idx, is_night):
    return f"{INST_NAMES[idx]}-{'IR' if is_night else 'D'}"
def cameras_for_layout(layout):
    if layout=="8day":     return [(i,False) for i in range(8)]
    elif layout=="8night": return [(i,True) for i in range(8)]
    elif layout=="16all":  return [(i,False) for i in range(8)]+[(i,True) for i in range(8)]
    elif layout=="4front": return [(i,False) for i in range(4)]
    elif layout=="4rear":  return [(i,False) for i in range(4,8)]
    elif layout=="8front": return [(i,False) for i in range(4)]+[(i,True) for i in range(4)]
    elif layout=="8rear":  return [(i,False) for i in range(4,8)]+[(i,True) for i in range(4,8)]
    return [(i,False) for i in range(8)]
def sev_color(r): return RED if r<10 else AMBER if r<25 else TEAL
def sev_label(r): return "CRITICAL" if r<10 else "WARNING" if r<25 else "DETECTED"
def qss():
    return f"""
    * {{ outline:none; }}
    QWidget {{ background:{BG}; color:{TEXT_PRI}; font-family:{FONT_UI}; font-size:{FONT_BODY}px; border:none; }}
    QLabel {{ background:transparent; color:{TEXT_PRI}; }}
    QFrame {{ background:{BG_CARD}; border:1px solid {BORDER}; }}
    QPushButton {{ background:{BG_PANEL}; color:{TEXT_SEC}; border:1px solid {BORDER};
                   border-radius:3px; padding:0;
                   font-family:{FONT_MONO}; font-size:{FONT_TINY}px; font-weight:bold; }}
    QPushButton:pressed {{ background:{TEAL_DIM}; border-color:{TEAL}; color:{TEAL}; }}
    QPushButton:checked {{ background:{TEAL_DIM}; border-color:{TEAL}; color:{TEAL}; }}
    QScrollBar:vertical {{ background:{BG_PANEL}; width:3px; border:none; }}
    QScrollBar::handle:vertical {{ background:{BORDER_LIT}; border-radius:1px; min-height:20px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
    """
