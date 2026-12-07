#!/usr/bin/env python3
"""ctwsave.py - offline editor for a GTA Chinatown Wars (DS, EU YGXP rev 0) save.

The 3DS port keeps the DS EEPROM image at sdmc:/3ds/ctw/ctw.sav (512 KB file, the game uses the first 8 KB).
Only the Python standard library is used.  Run with:  python3 -I ctwsave.py ...

  ctwsave.py info    SAVE [-v]                 what is in both slots (nothing is written)
  ctwsave.py trading SAVE OUT [--money N]      pass the story up to 0x346 (trading unlocked)
  ctwsave.py max     SAVE OUT [--money N]      all 60 story missions + every 100% item, sum exactly 1465
  ctwsave.py money   SAVE OUT N                only set the money

Safety: SAVE is only read.  OUT must not exist yet (the tool never overwrites a file).  The tool refuses a file
with an unknown size, game id, checksum, slot header or build string, edits every valid slot, recomputes the
checksum, re-reads OUT to check it, and prints every change it made.

Every offset below was checked by disassembly of the EU binary (addresses in the comments; overlay 0 = the
story/script overlay).  Slot-relative offsets: the slot is the 0xD90-byte sSaveGameData image.
"""
import argparse
import os
import random
import struct
import sys

# ---------------------------------------------------------------------------------------------- file layout
FILE_SIZES = (0x2000, 0x80000)     # bare 8 KB EEPROM image, or the port's 512 KB ctw.sav (PORT_SAVE_SIZE)
EEPROM = 0x2000
GAME_ID = 0xA731B56F               # cSaveGameMgr::GameIdValid 0x020FB46C
CSUM_FROM = 8                      # CalcChecksum 0x020FB284: u32 byte sum of card [8, 8+0x1FF8)
SLOT0 = 0x1EC                      # OffsetToFirstSaveSlot 0x020FB268 = 0x1B8 (cNetUserData 0x0201B8DC) + 0x34
STRIDE = 0xF00                     # GetSaveSlotHeader 0x020FA728: 0xF << 8 per slot
SLOT_LEN = 0xD90                   # GetSaveSlotData / SaveCurrent write 0xD90 bytes
BUILD = b" 534 (15:52:20 01/23/09)"  # *0x0215E1C4 -> 0x0215E214, compared with STD_CompareNString(.., 0x20)
HDR_U16 = (0x19, 0xD90, 0x4BF, 0x55B)  # GetSaveSlotHeader; written by WriteHeaderPartOfSaveGameData 0x020FAE00

# ---------------------------------------------------------------------------------------------- slot layout
CODE = 0x048                       # sCodeSaveData = mgr+0xDF4 (WriteCodePartOfSaveGameData 0x020FAE3C)
C_MONEY = CODE + 0x08              # u32 = player+0xE74; RestoreGame.. -> cPlayer::GiveMoney (caps 99 999 999)
C_FLAGS = CODE + 0x0C              # u32 0x021F114C: bit 26 autosave on, bit 20 gold membership (0x020B3350)
C_AMMO = CODE + 0x1A               # s16[11] ammo per weapon slot
C_HEALTH = CODE + 0xAC             # u8 (always written as 0x7F)
C_ARMOUR = CODE + 0xAD             # u8 = player+0x212
C_WEAPON = CODE + 0xAE             # s8[11] weapon type per slot, 0x1D = empty
C_STORYPICK = CODE + 0xBD          # u8[2] chosen by SetTimeToCompleteStoryMissions 0x020B3FA4
MONEY_MAX = 99999999               # 0x5F5E0FF in cPlayer::GiveMoney 0x020376A0
AUTOSAVE_BIT = 1 << 26
GOLD_BIT = 1 << 20

STATS = 0x1CC                      # cStatsManager [+4] = 0x021F12C4 (= mgr+0xF78)
S_PLAYTIME = STATS + 0x04          # AddTotalPlayingTime 0x020B46F8
S_TIME100 = STATS + 0x08           # Has100Percent 0x020B3F90 reads it; CheckFor100.. writes stats+4 here
S_STORYTIME = STATS + 0x0C         # SetTimeToCompleteStoryMissions
S_LIONS = STATS + 0x6C             # u16, IncLionsCollected 0x020B4818, counted by SumUpPercentageComplete
S_PASSED = STATS + 0xC4            # top byte = missions passed (IncMissionsPassed 0x020B49B0)
S_CHEATED = STATS + 0xC8           # bits 12..23 = times cheated (IncTimesCheated 0x020B49F4)

SS = 0x460                         # SaveGameImpl::SaveStruct() 0x020B2AF8 = 0x021F1558 = slot + 0x460
MISSION_ST = SS + 0x000            # 2 bits per mission index, 3 = passed (SetMissionPassed 0x020B37F4)
SAFEHOUSE = SS + 0x034             # 21 bits (SafehouseOwned 0x020B2C7C, TotalSafehousesOwned loops 0x15)
PACKAGE = SS + 0x038               # 100 bits, CCTV cameras (PackageCollected 0x020B3D30)
USJ = SS + 0x048                   # 30 bits, unique stunt jumps (USJCompleted 0x020B3D88)
MEDAL = SS + 0x04C                 # 2 bits x 85 ambient missions, 3 = gold (SetAmbientMissionMedal 0x020B3E10)
SOCIALCLUB = SS + 0x064            # 2 bits per eSocialClubUnlocks (SocialClubContentUnlocked 0x020B3980)
EMAIL = SS + 0x068                 # 8 bytes per PDA email (AddEmailData 0x020B2D28), up to 77
DELAYED = SS + 0x2D0               # 10 bytes per delayed email (AddDelayedEmailData 0x020B2F30), up to 3
AMMO_ITEM = SS + 0x2EE             # 4 bytes per Ammu-Nation item (AmmozoneData 0x020B30D4), up to 28:
                                   #   u16 cost, byte 2 = status (bits 0-1: 0 locked, 1 on sale, 2 offer)
                                   #   | weapon << 2, byte 3 = amount (AmmozoneAddWeapon 0x020AB27C)
PREREQ = SS + 0x3EA                # u16[3] per mission index (PreReq 0x020B389C)
MAIL_SLOT = SS + 0x6D2             # u16[4] pending mission emails (SaveGameImpl::MissionEmail 0x020B38DC)
LAST_PASSED = SS + 0x704           # u16 (LastMissionPassed 0x020B3920)
PREREQ_N = SS + 0x70A              # u8 per mission index (PreReqCount 0x020B3870)
N_EMAIL = SS + 0x797
N_DELAYED = SS + 0x798
N_AMMO = SS + 0x799                # NumAmmozoneItems 0x020B30A0
N_ORDERS = SS + 0x79A
RAND_ENC = SS + 0x79F              # u8[8], 0x80 = not met (Get/SetRandomEncounterNumber 0x020B3934)
TRADE_ACH = SS + 0x7A8             # u8[8] (TradeAchievementUnlocked 0x020B31F0)
DEALER = SS + 0x7E0                # u8[81] (DealerFound 0x020B3290, TotalDealersFound loops 0x51)
TRADE_APP = SS + 0x8AA             # u8 unlocked (UnlockTradeStatsApp 0x020B32E4), +1 installed (by the app)
AMMU_APP = SS + 0x8AC              # u8 unlocked (UnlockAmmunationApp 0x020B332C), +1 tutorial done
GANG_TURF = SS + 0x8F8             # u8 per gang (UnlockGangTurf 0x020B33B8)
TRADE_MAIL = SS + 0x901            # u8 (SubscribedToTradeEmails 0x020B33E4)

MAX_EMAIL, MAX_DELAYED, MAX_AMMO, MAX_ORDERS, MAX_MAIL_SLOT = 77, 3, 28, 11, 4

# ---------------------------------------------------------------------------------------------- game tables
# InitaliseMissionStructure of cActStructure (overlay 0, 0x0220E8FC): mission index -> id; contact for the story.
# 0..28 odd jobs, 29..36 the 8 random characters, 37..96 the 60 story missions, 97/98 Social Club extras.
ODD_JOBS = [0x2CF, 0x2CE] + list(range(0x2D0, 0x2E1)) + list(range(0x2E4, 0x2EE))
RANDOM_CHARS = list(range(0x310, 0x318))
STORY_WITH_CONTACT = (
    [(m, 0x336) for m in range(0x344, 0x352)]
    + [(m, 0x33A) for m in range(0x368, 0x373)]
    + [(m, 0x338) for m in (0x352, 0x353, 0x354, 0x355, 0x357, 0x359, 0x35C, 0x35D, 0x35E)]
    + [(m, 0x337) for m in (0x356, 0x358, 0x35A, 0x35B, 0x37F)]
    + [(m, 0x339) for m in range(0x35F, 0x368)]
    + [(m, 0x33D) for m in range(0x377, 0x37B)]
    + [(m, 0x33F) for m in range(0x37B, 0x37F)]
    + [(m, 0x33B) for m in range(0x373, 0x377)])
SOCIAL_CLUB = [(0x381, 0x380), (0x382, 0x380)]
MISSION_IDS = ODD_JOBS + RANDOM_CHARS + [m for m, _ in STORY_WITH_CONTACT] + [m for m, _ in SOCIAL_CLUB]
N_MISSIONS = 99
INDEX = {m: i for i, m in enumerate(MISSION_IDS)}
CONTACT = dict(STORY_WITH_CONTACT + SOCIAL_CLUB)
STORY = [m for m, _ in STORY_WITH_CONTACT]          # indices 37..96, 10 points each
assert len(MISSION_IDS) == N_MISSIONS and len(STORY) == 60 and INDEX[0x344] == 37 and INDEX[0x381] == 97

LABEL = {0x344: "Yu Jian, первая миссия", 0x346: "после неё открывается торговля",
         0x352: "после неё приходит письмо Ammu-Nation", 0x372: "последняя сюжетная (игра пройдена)",
         0x381: "Social Club, в 100% не входит", 0x382: "Social Club, в 100% не входит"}

# AddPreReqForMission (cActStructure) calls in InitaliseMissionStructure: (mission, prerequisite)
PREREQ_EDGES = [(0x34D, 0x344), (0x345, 0x34D), (0x34E, 0x345), (0x34F, 0x34E), (0x346, 0x34F), (0x347, 0x346),
                (0x348, 0x349), (0x348, 0x354), (0x348, 0x360), (0x349, 0x347), (0x34A, 0x34C), (0x34B, 0x348),
                (0x34C, 0x34B), (0x34C, 0x356), (0x34C, 0x36A), (0x350, 0x36B), (0x351, 0x370), (0x368, 0x355),
                (0x36A, 0x368), (0x369, 0x34A), (0x369, 0x345), (0x36B, 0x369), (0x36B, 0x34A), (0x36F, 0x364),
                (0x36D, 0x36F), (0x36C, 0x378), (0x36C, 0x373), (0x36C, 0x37C), (0x36E, 0x37A), (0x36E, 0x376)]

# cScriptEmailManager::Init (overlay 0, 0x0220C01C) -> Add(type, subject, body, unlock, prereq, now):
# "unlock" = sent when that mission is passed; "prereq" = the mission needs this email read
# (cMission::IsAvailable 0x020A6190) and the email is sent once the mission has no prerequisites left.
EMAILS = [
    (0x003, 0x538, 0x4C6, 0x34F, 0, 0), (0x003, 0x4C5, 0x4C4, 0x352, 0, 0), (0x002, 0x537, 0x4C5, 0x344, 0, 1),
    (0x336, 0x4C8, 0x4C0, 0, 0x34D, 1), (0x336, 0x4C9, 0x4C1, 0, 0x34E, 0), (0x336, 0x4CA, 0x4C2, 0, 0x346, 0),
    (0x336, 0x4CB, 0x4C3, 0x346, 0, 0), (0x336, 0x4CC, 0x4C4, 0, 0x348, 0), (0x336, 0x4CD, 0x4C5, 0x34A, 0, 0),
    (0x336, 0x4CE, 0x4C6, 0, 0x34C, 0), (0x336, 0x4CF, 0x4C7, 0, 0x350, 0), (0x336, 0x4D0, 0x4C8, 0x350, 0, 0),
    (0x336, 0x4D1, 0x4C9, 0, 0x351, 0), (0x336, 0x4D2, 0x4CA, 0x351, 0, 0), (0x336, 0x4D3, 0x4CE, 0x373, 0, 0),
    (0x336, 0x4D4, 0x4CF, 0, 0x34B, 0), (0x33A, 0x4D5, 0x4C0, 0, 0x368, 0), (0x33A, 0x4D6, 0x4C1, 0, 0x369, 0),
    (0x33A, 0x4D8, 0x4C3, 0, 0x36A, 0), (0x33A, 0x4D9, 0x4C4, 0, 0x36B, 0), (0x33A, 0x4DB, 0x4C6, 0, 0x36C, 0),
    (0x33A, 0x4DC, 0x4C7, 0x36C, 0, 0), (0x33A, 0x4DD, 0x4C8, 0, 0x36D, 0), (0x33A, 0x4DF, 0x4CA, 0, 0x36E, 0),
    (0x33A, 0x4E0, 0x4CB, 0, 0x36F, 0), (0x33A, 0x4E1, 0x4CC, 0, 0x370, 0), (0x33A, 0x4E3, 0x4CE, 0, 0x371, 0),
    (0x3DA, 0x54B, 0x54C, 0x372, 0, 0), (0x338, 0x4E4, 0x4C0, 0, 0x352, 0), (0x338, 0x4E5, 0x4C1, 0, 0x355, 0),
    (0x338, 0x4E6, 0x4C2, 0, 0x356, 0), (0x338, 0x4E7, 0x4C3, 0, 0x357, 0), (0x336, 0x4E8, 0x4CB, 0, 0x358, 0),
    (0x338, 0x4E9, 0x4C4, 0, 0x359, 0), (0x338, 0x4EC, 0x4C5, 0, 0x35C, 0), (0x337, 0x4EA, 0x4C5, 0, 0x35A, 0),
    (0x336, 0x4ED, 0x4CD, 0, 0x35D, 0), (0x339, 0x4EE, 0x4C0, 0, 0x35F, 0), (0x339, 0x4EF, 0x4C1, 0x360, 0, 0),
    (0x339, 0x4F0, 0x4C2, 0, 0x361, 0), (0x339, 0x4F1, 0x4C3, 0, 0x366, 0), (0x339, 0x4F2, 0x4C4, 0, 0x364, 0),
    (0x339, 0x4F3, 0x4C5, 0, 0x365, 0), (0x33C, 0x4F4, 0x4C0, 0, 0x373, 0), (0x33C, 0x4F5, 0x4C1, 0, 0x374, 0),
    (0x33C, 0x4F6, 0x4C2, 0, 0x375, 0), (0x337, 0x4F7, 0x4C6, 0, 0x37F, 0), (0x337, 0x4F8, 0x4C7, 0, 0x376, 0),
    (0x337, 0x4F9, 0x4C4, 0x35A, 0, 1), (0x33E, 0x4FA, 0x4C4, 0, 0x377, 0), (0x33E, 0x4FB, 0x4C0, 0, 0x379, 0),
    (0x33E, 0x4FC, 0x4C1, 0x379, 0, 0), (0x33E, 0x4FE, 0x4C3, 0, 0x37A, 0), (0x337, 0x4FF, 0x4C0, 0, 0x37B, 0),
    (0x337, 0x500, 0x4C1, 0, 0x37C, 0), (0x337, 0x501, 0x4C2, 0, 0x37D, 0), (0x337, 0x502, 0x4C3, 0, 0x37E, 0),
    (0x380, 0x54D, 0x4C1, 0, 0x381, 0), (0x380, 0x54E, 0x4C2, 0, 0x382, 0)]

# cAmmuNationManager::Init (overlay 0, 0x0220E194, runs only for a new game) builds this catalogue with
# AmmozoneAddWeapon(weapon, cost, amount) and then AmmozoneSetWeaponAvailable(weapon, on).
AMMU_CATALOGUE = [(0x05, 200, 10, 1), (0x07, 1200, 7, 1), (0x06, 450, 7, 0), (0x08, 350, 9, 1), (0x09, 1500, 5, 1),
                  (0x0A, 600, 9, 0), (0x0B, 800, 5, 0), (0x0C, 1000, 5, 1), (0x0D, 2500, 6, 0), (0x0E, 3500, 5, 1),
                  (0x0F, 10000, 1, 0), (0x10, 6000, 2, 0), (0x11, 8000, 1, 0), (0x14, 350, 7, 0), (0x15, 300, 4, 0),
                  (0x16, 150, 7, 0), (0x17, 500, 7, 1), (0x1B, 10000, 0, 0), (0x1A, 500, 0, 0), (0x13, 300, 0, 1)]
# SetMissionUnlocks of cAmmuNationManager (overlay 0, 0x02211210), called by DoLevelLocks for each passed mission.
AMMU_UNLOCKS = {0x348: (0x0A, 0x16, 0x1A), 0x34C: (0x0B, 0x06), 0x351: (0x0F,), 0x356: (0x15,),
                0x36B: (0x0D, 0x14), 0x36C: (0x10,), 0x36E: (0x11,)}
GOLD_ITEM, GOLD_MISSION = 0x1B, 0x358   # on sale once 0x358 is passed, the app is on and gold is not bought yet

# Random characters: number of sRandContactInfo::Define calls per character in cRandEncManager::Init
# (overlay 0, 0x0220DCFC); IsStrandComplete 0x02208AA8: stored count == that number.
RAND_LEN = [2, 2, 2, 1, 3, 1, 2, 1]
N_SAFEHOUSE, N_CAMERA, N_USJ, N_MEDAL, N_TRADE_ACH, N_DEALER_PCT, N_DEALER = 21, 100, 30, 85, 8, 80, 81
TOTAL_POINTS = 1465                # 0x5B9 in SumUpPercentageComplete 0x020FB544
HUNDRED = 100 << 12                # CheckFor100PercentComplete 0x020FB6C8 needs exactly this


class SaveError(Exception):
    pass


def u16(b, o): return struct.unpack_from("<H", b, o)[0]
def u32(b, o): return struct.unpack_from("<I", b, o)[0]
def checksum(f): return sum(f[CSUM_FROM:EEPROM]) & 0xFFFFFFFF


def percent_fixed(points):
    """The game's own fixed-point steps: Divide(points << 44, 1465 << 12) >> 20, then * (100 << 12) >> 12."""
    f = ((points << 44) // (TOTAL_POINTS << 12)) >> 20
    return (f * (100 << 12)) >> 12


def fmt_pct(points): return "%.2f%%" % (percent_fixed(points) / 4096.0)
def mname(m):
    s = "%#05x" % m
    return s + (" (%s)" % LABEL[m] if m in LABEL else "")


class Slot:
    """One sSaveGameData image (0xD90 bytes) with the game's accessors and a log of every change."""

    def __init__(self, n, data):
        self.n, self.d, self.log, self.notes = n, bytearray(data), [], []

    # --- raw access with logging
    def say(self, text): self.log.append(text)

    def _set(self, fmt, off, val, what):
        old = struct.unpack_from(fmt, self.d, off)[0]
        if old != val:
            struct.pack_into(fmt, self.d, off, val)
            if what:
                self.say("%s: %s -> %s" % (what, old, val))
        return old != val

    def set8(self, off, val, what=None): return self._set("<B", off, val, what)
    def set16(self, off, val, what=None): return self._set("<H", off, val, what)
    def set32(self, off, val, what=None): return self._set("<I", off, val, what)

    def bit(self, base, i): return (u32(self.d, base + (i >> 5) * 4) >> (i & 31)) & 1

    def setbit(self, base, i):
        o = base + (i >> 5) * 4
        struct.pack_into("<I", self.d, o, u32(self.d, o) | (1 << (i & 31)))

    def get2(self, base, i): return (u32(self.d, base + (i >> 4) * 4) >> ((i & 15) * 2)) & 3

    def set2(self, base, i, v):
        o, sh = base + (i >> 4) * 4, (i & 15) * 2
        struct.pack_into("<I", self.d, o, (u32(self.d, o) & ~(3 << sh)) | ((v & 3) << sh))

    # --- missions
    def status(self, m): return self.get2(MISSION_ST, INDEX[m])
    def passed(self, m): return self.status(m) == 3
    def prereq_n(self, m): return self.d[PREREQ_N + INDEX[m]]
    def prereqs(self, m): return list(struct.unpack_from("<3H", self.d, PREREQ + INDEX[m] * 6))

    def remove_prereq(self, m, gone):
        """cPreReqManager::RemovePreReq (overlay 0, 0x02210F88): clear the first slot equal to 'gone'."""
        if not self.prereq_n(m):
            return
        p = self.prereqs(m)
        for k in range(3):
            if p[k] == gone:
                struct.pack_into("<H", self.d, PREREQ + INDEX[m] * 6 + 2 * k, 0)
                self.d[PREREQ_N + INDEX[m]] -= 1
                self.say("миссия %s: снято условие %#05x (осталось условий: %d)"
                         % (mname(m), gone, self.prereq_n(m)))
                return

    def pass_mission(self, m, why=""):
        """cActStructure::PassMission (overlay 0, 0x02210EA0), only the parts the save keeps."""
        if INDEX[m] == 0:
            return
        if not self.passed(m):
            old = self.status(m)
            self.set2(MISSION_ST, INDEX[m], 3)
            self.say("миссия %s: статус %d -> 3 (пройдена)%s" % (mname(m), old, why))
            # CompletePriorMissions 0x02210E30: pass the prerequisites first (recursive)
            for _ in range(4):
                if not self.prereq_n(m):
                    break
                nxt = next((x for x in self.prereqs(m) if x), 0)
                if nxt not in INDEX or nxt == m:
                    raise SaveError("слот %d: у миссии %#x непонятное условие %#x" % (self.n, m, nxt))
                self.pass_mission(nxt, ", нужна для %#05x" % m)
            else:
                raise SaveError("слот %d: условия миссии %#x не снимаются" % (self.n, m))
        for other in MISSION_IDS:
            self.remove_prereq(other, m)
        self.level_locks(m)

    def level_locks(self, m):
        """cActStructure::DoLevelLocks (overlay 0, 0x02210FC4): the effects the save keeps and the game does not
        work out again on load (world swaps, gates, contacts, GPS lock, Ammu app relock come back by themselves
        from the passed statuses: LoadSaveInfo 0x022115B0, ResetWorldDefaults 0x0220A660)."""
        for w in AMMU_UNLOCKS.get(m, ()):
            self.ammo_available(w, "за миссию %#05x" % m)
        if self.d[AMMU_APP] and self.passed(GOLD_MISSION) and not (u32(self.d, C_FLAGS) & GOLD_BIT):
            self.ammo_available(GOLD_ITEM, "золотое членство")
        if self.send_emails:
            self.send_mission_emails(m)
        if m == 0x346:
            self.set8(GANG_TURF + 8, 1, "территория банды 8 (UnlockGangTurf)")
            self.dealer_found(0x12)
            self.dealer_found(0x02)
            self.set8(TRADE_APP, 1, "приложение статистики торговли открыто")
            self.set8(TRADE_MAIL, 1, "подписка на письма о торговле")
        if m == 0x372:  # SetTimeToCompleteStoryMissions 0x020B3FA4 (the end-game launch itself is not saved)
            if not u32(self.d, S_STORYTIME):
                self.set32(S_STORYTIME, u32(self.d, S_PLAYTIME), "время прохождения сюжета (stats+0xC)")
            rng = random.Random(0x372)
            a, b = self.d[C_STORYPICK], self.d[C_STORYPICK + 1]
            while a == 0 or a >= 0x80:
                a = rng.randrange(20)
            while b == 0 or b == a or b >= 0x80:
                b = rng.randrange(20)
            self.set8(C_STORYPICK, a, "послесюжетный выбор 1 (code+0xBD)")
            self.set8(C_STORYPICK + 1, b, "послесюжетный выбор 2 (code+0xBE)")

    # --- emails (only 'trading' sends them; see send_mission_emails)
    send_emails = False

    def emails(self): return [u16(self.d, EMAIL + 8 * i + 2) for i in range(self.d[N_EMAIL])]
    def delayed(self): return [u16(self.d, DELAYED + 10 * i + 2) for i in range(self.d[N_DELAYED])]

    def send_mission_emails(self, passed_id):
        """SendMissionEmails of cScriptEmailManager (overlay 0, 0x02211344), sent at once (the game's own path
        when skipping), into the PDA list (AddEmailData 0x020B2D28: u16 from, u16 subject, u16 body, u8 0,
        u8 flags 1 unread | 4 | 2,0x10 for mission emails)."""
        have = set(self.emails()) | set(self.delayed())
        for typ, subj, body, unlock, prereq, _now in EMAILS:
            if subj in have:
                continue
            if unlock:
                if unlock != passed_id:
                    continue
            elif not prereq or self.prereq_n(prereq):
                continue
            elif prereq == 0x381 and not self.get2(SOCIALCLUB, 2):
                continue
            n = self.d[N_EMAIL]
            if n >= MAX_EMAIL:
                self.notes.append("письмо %#x не отправлено: ящик КПК полон" % subj)
                continue
            flags = 1 | 4 | (2 | 0x10 if prereq else 0)
            if prereq and self.passed(prereq):
                flags &= ~1   # the player must have read it to start that mission
            elif prereq:      # AddMissionTriggerEmail 0x02211574
                slots = [u16(self.d, MAIL_SLOT + 2 * k) for k in range(MAX_MAIL_SLOT)]
                if 0 in slots:
                    struct.pack_into("<H", self.d, MAIL_SLOT + 2 * slots.index(0), subj)
            struct.pack_into("<HHHBB", self.d, EMAIL + 8 * n, typ, subj, body, 0, flags)
            self.d[N_EMAIL] = n + 1
            have.add(subj)
            self.say("письмо КПК %#x от %#x (%s)" % (subj, typ, "за миссию %#05x" % unlock if unlock else
                                                     "открывает миссию %#05x" % prereq))

    # --- Ammu-Nation, dealers
    def ammo_items(self):
        out = []
        for i in range(self.d[N_AMMO]):
            o = AMMO_ITEM + 4 * i
            out.append((i, self.d[o + 2] >> 2, u16(self.d, o), self.d[o + 2] & 3, self.d[o + 3]))
        return out

    def ammo_available(self, weapon, why):
        """AmmozoneSetWeaponAvailable of PDAImpl 0x020AB418: the first item with that weapon -> status 1."""
        for i, w, _cost, st, _amt in self.ammo_items():
            if w == weapon:
                if st != 1:
                    o = AMMO_ITEM + 4 * i + 2
                    self.d[o] = (self.d[o] & ~3) | 1
                    self.say("Ammu-Nation: оружие #%d в продаже (статус %d -> 1, %s)" % (weapon, st, why))
                return
        self.notes.append("Ammu-Nation: оружия #%d нет в каталоге, пропущено" % weapon)

    def dealer_found(self, i):
        """WorldImpl::DealerFound 0x020C07B4 (with the trade achievements it checks)."""
        self.set8(DEALER + i, 1, "дилер %d найден" % i)
        total = sum(1 for k in range(N_DEALER) if self.d[DEALER + k])
        if not self.d[TRADE_ACH + 5] and total == 40:
            self.set8(TRADE_ACH + 5, 1, "достижение торговли 5 (40 дилеров)")
        if not self.d[TRADE_ACH + 6] and total == 80:
            self.set8(TRADE_ACH + 6, 1, "достижение торговли 6 (80 дилеров)")

    # --- 100 %
    def terms(self):
        """cSaveGameMgr's SumUpPercentageComplete 0x020FB544, term by term."""
        d = self.d
        t = {"story": 10 * sum(1 for i in range(37, 99) if i not in (97, 98) and self.get2(MISSION_ST, i) == 3),
             "safehouses": 3 * sum(self.bit(SAFEHOUSE, i) for i in range(N_SAFEHOUSE)),
             "cameras": sum(self.bit(PACKAGE, i) for i in range(N_CAMERA)),
             "jumps": 2 * sum(self.bit(USJ, i) for i in range(N_USJ)),
             "medals": 4 * sum(1 for i in range(N_MEDAL) if self.get2(MEDAL, i)),
             "trade": 10 * sum(1 for i in range(N_TRADE_ACH) if d[TRADE_ACH + i]),
             "dealers": sum(1 for i in range(N_DEALER_PCT) if d[DEALER + i]),
             "randoms": 10 * sum(d[RAND_ENC + i] for i in range(8) if d[RAND_ENC + i] != 0x80),
             "lions": u16(d, S_LIONS)}
        return t

    def points(self): return sum(self.terms().values())

    def check_for_100(self):
        """cSaveGameMgr's CheckFor100PercentComplete 0x020FB6C8."""
        if percent_fixed(self.points()) == HUNDRED and not u32(self.d, S_TIME100):
            self.set32(S_TIME100, u32(self.d, S_PLAYTIME), "отметка 100% (stats+8 = время игры)")
            if not u32(self.d, S_TIME100):
                self.notes.append("время игры 0: отметку 100% игра поставит сама при следующем сохранении")

    # --- validation of the slot contents (refuse anything that does not look like this game version)
    def sanity(self):
        d = self.d
        if d[N_EMAIL] > MAX_EMAIL or d[N_DELAYED] > MAX_DELAYED or d[N_AMMO] > MAX_AMMO or d[N_ORDERS] > MAX_ORDERS:
            raise SaveError("слот %d: счётчики писем/Ammu-Nation вне пределов - другая версия игры?" % self.n)
        for m in MISSION_IDS:
            p, n = self.prereqs(m), self.prereq_n(m)
            if n > 3 or n != sum(1 for x in p if x) or any(x and x not in INDEX for x in p):
                raise SaveError("слот %d: таблица условий миссий не похожа на эту игру (%#x)" % (self.n, m))
        for _i, w, _c, _s, _a in self.ammo_items():
            if w not in [x[0] for x in AMMU_CATALOGUE]:
                self.notes.append("в каталоге Ammu-Nation неизвестное оружие #%d" % w)


# ---------------------------------------------------------------------------------------------- file level
def load(path):
    with open(path, "rb") as fh:
        f = bytearray(fh.read())
    if len(f) not in FILE_SIZES:
        raise SaveError("%s: размер %d байт - ожидается %d (ctw.sav порта) или %d" % (path, len(f), FILE_SIZES[1],
                                                                                 FILE_SIZES[0]))
    if u32(f, 0) != GAME_ID:
        raise SaveError("%s: это не сохранение GTA Chinatown Wars (game id %#010x)" % (path, u32(f, 0)))
    if u32(f, 4) != checksum(f):
        raise SaveError("%s: контрольная сумма не сходится (%#010x, должна быть %#010x) - файл повреждён, "
                        "игра его не примет" % (path, u32(f, 4), checksum(f)))
    return f


def slot_state(f, n):
    """'ok', 'empty' (never written: all zero / 0xFF) or 'foreign' (written, but not by this game version)."""
    o = SLOT0 + n * STRIDE
    h = f[o:o + 0x48]
    if all(b == 0 for b in h) or all(b == 0xFF for b in h):
        return "empty"
    if struct.unpack_from("<4H", h, 0) != HDR_U16 or bytes(h[8:8 + len(BUILD) + 1]) != BUILD + b"\0":
        return "foreign"
    return "ok"


def slots(f):
    out = []
    for n in (0, 1):
        st = slot_state(f, n)
        if st == "foreign":
            raise SaveError("слот %d: заголовок или версия сборки не совпадают (EU YGXP, сборка%s) - "
                            "отказ, ничего не записано" % (n, BUILD.decode()))
        if st == "ok":
            o = SLOT0 + n * STRIDE
            s = Slot(n, f[o:o + SLOT_LEN])
            s.sanity()
            out.append(s)
    if not out:
        raise SaveError("в файле нет ни одного сохранения игры (оба слота пустые): сначала сохранитесь в игре")
    return out


def stamp(s):
    y, mo, da = struct.unpack_from("<3I", s.d, 0x28)
    hh, mi, se = struct.unpack_from("<3I", s.d, 0x38)
    return "20%02d-%02d-%02d %02d:%02d:%02d" % (y, mo, da, hh, mi, se)


def compact(ms):
    return " ".join("%#05x" % m for m in ms) if ms else "-"


def info(path, verbose=False):
    f = load(path)
    print("%s: %d байт, game id в порядке, контрольная сумма %#010x в порядке" % (path, len(f), u32(f, 4)))
    for n in (0, 1):
        if slot_state(f, n) == "empty":
            print("\nслот %d: пустой" % n)
    for s in slots(f):
        d = s.d
        t = s.terms()
        p = sum(t.values())
        story_done = [m for m in STORY if s.passed(m)]
        print("\nслот %d: сохранён %s" % (s.n, stamp(s)))
        print("  деньги $%d, здоровье %d, броня %d, автосохранение %s, читы вводились %d раз"
              % (u32(d, C_MONEY), d[C_HEALTH], d[C_ARMOUR], "вкл" if u32(d, C_FLAGS) & AUTOSAVE_BIT else "выкл",
                 (u32(d, S_CHEATED) >> 12) & 0xFFF))
        print("  процент (формула игры): %d/%d очков = %s%s" % (p, TOTAL_POINTS, fmt_pct(p),
                                                                ", отметка 100% стоит" if u32(d, S_TIME100) else ""))
        ru = {"story": "сюжет", "safehouses": "убежища", "cameras": "камеры", "jumps": "прыжки", "medals": "медали",
              "trade": "торговля", "dealers": "дилеры", "randoms": "персонажи", "lions": "львы"}
        print("    " + ", ".join("%s %d" % (ru[k], v) for k, v in t.items()))
        print("  сюжет: пройдено %d/60: %s" % (len(story_done), compact(story_done)))
        ready = [m for m in STORY if not s.passed(m) and not s.prereq_n(m)]
        print("  без условий, но не пройдены (доступны, если пришло письмо): %s" % compact(ready))
        if 0x344 in story_done:
            print("  первая миссия: %s" % mname(0x344))
        if s.passed(0x372):
            print("  игра пройдена (%s)" % mname(0x372))
        odd = sum(1 for m in ODD_JOBS if s.passed(m))
        print("  подработки пройдены: %d/%d, случайные персонажи: %s" % (
            odd, len(ODD_JOBS), " ".join("%d/%d" % (0 if d[RAND_ENC + i] == 0x80 else d[RAND_ENC + i], RAND_LEN[i])
                                         for i in range(8))))
        sh = [i for i in range(N_SAFEHOUSE) if s.bit(SAFEHOUSE, i)]
        de = [i for i in range(N_DEALER) if d[DEALER + i]]
        print("  убежища: %d/%d %s" % (len(sh), N_SAFEHOUSE, sh))
        print("  дилеры найдены: %d/%d%s" % (len(de), N_DEALER, (" " + str(de)) if verbose else ""))
        print("  торговля: приложение %s, банды %s" % ("открыто" if d[TRADE_APP] else "закрыто",
                                                    [d[GANG_TURF + i] for i in range(9)]))
        items = s.ammo_items()
        print("  Ammu-Nation: приложение %s, обучение %s, предметов в каталоге %d (в продаже %d)" % (
            "открыто" if d[AMMU_APP] else "закрыто", "пройдено" if d[AMMU_APP + 1] else "нет", len(items),
            sum(1 for it in items if it[3])))
        names = {0: "закрыт", 1: "в продаже", 2: "скидка", 3: "?"}
        for i, w, cost, st, amt in items:
            print("    #%-2d оружие %#04x  $%-6d x%-3d %s" % (i, w, cost, amt, names[st]))
        carried = [(d[C_WEAPON + i], struct.unpack_from("<h", d, C_AMMO + 2 * i)[0]) for i in range(11)]
        carried = [(w, a) for w, a in carried if w not in (0x1D, 0xFF)]
        print("  оружие у игрока: %s" % (", ".join("%#04x (патроны %d)" % wa for wa in carried) or "нет"))
        print("  писем в КПК: %d, отложенных: %d" % (d[N_EMAIL], d[N_DELAYED]))
        if verbose:
            for m in MISSION_IDS:
                i = INDEX[m]
                print("    миссия №%-2d %#05x  статус %d  условия %d %s%s" % (
                    i, m, s.status(m), s.prereq_n(m), compact([x for x in s.prereqs(m) if x]),
                    ("  " + LABEL[m]) if m in LABEL else ""))
        for nt in s.notes:
            print("  заметка: %s" % nt)


# ---------------------------------------------------------------------------------------------- edits
def edit_money(s, money):
    if money is not None:
        s.set32(C_MONEY, min(money, MONEY_MAX), "деньги")


def edit_trading(s, money):
    """The '--upto 0x346' closure exactly as the game passes it (CompletePriorMissions recursion)."""
    s.send_emails = True
    if not s.passed(0x344):
        s.notes.append("первая миссия ещё не пройдена: первое убежище (его даёт миссия 0x344) не выдаётся")
    if s.passed(0x346):
        s.notes.append("торговля уже открыта (0x346 пройдена)")
    else:
        s.pass_mission(0x346)
    edit_money(s, money)


def edit_max(s, money):
    """Every story mission passed (in the game's own order), then every 100% term at its maximum."""
    s.send_emails = False
    before = s.points()
    s.set8(AMMU_APP, 1, "приложение Ammu-Nation открыто (письмо после 0x352)")
    for m in STORY:
        if not s.passed(m):
            s.pass_mission(m)
    for m in STORY:   # a consistent save has none left; kept as a guard
        if s.prereq_n(m) or any(s.prereqs(m)):
            s.d[PREREQ_N + INDEX[m]] = 0
            struct.pack_into("<3H", s.d, PREREQ + INDEX[m] * 6, 0, 0, 0)
            s.say("миссия %#05x: оставшиеся условия сброшены принудительно" % m)

    def bits(base, count, what):
        n0 = sum(s.bit(base, i) for i in range(count))
        for i in range(count):
            s.setbit(base, i)
        if n0 != count:
            s.say("%s: %d -> %d" % (what, n0, count))

    bits(SAFEHOUSE, N_SAFEHOUSE, "убежища")
    bits(PACKAGE, N_CAMERA, "камеры")
    bits(USJ, N_USJ, "трюковые прыжки")
    g0 = sum(1 for i in range(N_MEDAL) if s.get2(MEDAL, i) == 3)
    for i in range(N_MEDAL):
        s.set2(MEDAL, i, 3)
    if g0 != N_MEDAL:
        s.say("золотые медали подработок: %d -> %d" % (g0, N_MEDAL))
    for i in range(N_TRADE_ACH):
        s.set8(TRADE_ACH + i, 1, "достижение торговли %d" % i)
    d0 = sum(1 for i in range(N_DEALER_PCT) if s.d[DEALER + i])
    for i in range(N_DEALER_PCT):
        s.d[DEALER + i] = 1
    if d0 != N_DEALER_PCT:
        s.say("дилеры (для 100%%): %d -> %d" % (d0, N_DEALER_PCT))
    for i in range(8):
        cur = s.d[RAND_ENC + i]
        if cur == 0x80 or cur < RAND_LEN[i]:
            s.set8(RAND_ENC + i, RAND_LEN[i], "случайный персонаж %d (0x80 = не встречен)" % i)
    rest = s.points() - u16(s.d, S_LIONS)
    need = TOTAL_POINTS - rest
    if 0 <= need and need >= u16(s.d, S_LIONS):
        s.set16(S_LIONS, need, "львы удачи (stats+0x6C)")
    if s.points() != TOTAL_POINTS:
        raise SaveError("слот %d: сумма %d вместо %d - отказ" % (s.n, s.points(), TOTAL_POINTS))
    s.check_for_100()
    if s.points() != before:
        s.say("процент: %s -> %s" % (fmt_pct(before), fmt_pct(s.points())))
    edit_money(s, money)


def write_edit(src, out, fn, money):
    if os.path.exists(out):
        raise SaveError("%s уже существует - укажите новое имя файла (старые файлы не перезаписываются)" % out)
    if money is not None and money < 0:
        raise SaveError("деньги не могут быть отрицательными")
    f = load(src)
    orig = bytes(f)
    edited = slots(f)
    for s in edited:
        fn(s, money)
        f[SLOT0 + s.n * STRIDE:SLOT0 + s.n * STRIDE + SLOT_LEN] = s.d
    old_sum = u32(f, 4)
    struct.pack_into("<I", f, 4, checksum(f))
    allowed = [(4, 8)] + [(SLOT0 + s.n * STRIDE, SLOT0 + s.n * STRIDE + SLOT_LEN) for s in edited]
    changed = [i for i in range(len(f)) if f[i] != orig[i]]
    # explicit checks (not assert: they must also run under python -O)
    if not all(any(a <= i < b for a, b in allowed) for i in changed):
        raise SaveError("внутренняя ошибка: изменение вне слотов - ничего не записано")
    with open(out, "xb") as fh:    # exclusive create: never overwrites an existing file
        try:
            fh.write(f)
        except BaseException:
            fh.close()
            os.remove(out)         # do not leave a half-written file behind
            raise
    try:
        check = load(out)          # re-read: id, size and checksum must pass the same checks as the game's
        if bytes(check) != bytes(f) or [s.n for s in slots(check)] != [s.n for s in edited]:
            raise SaveError("записанный файл при проверке не совпал - он удалён")
    except BaseException:
        os.remove(out)
        raise
    for s in edited:
        print("\nслот %d (%s):" % (s.n, stamp(s)))
        for line in s.log or ["без изменений"]:
            print("  " + line)
        for nt in s.notes:
            print("  заметка: " + nt)
        o = SLOT0 + s.n * STRIDE
        print("  итог: %d байт изменено, процент %s, деньги $%d" % (
            sum(1 for i in changed if o <= i < o + SLOT_LEN), fmt_pct(s.points()), u32(s.d, C_MONEY)))
    print("\nконтрольная сумма %#010x -> %#010x" % (old_sum, u32(f, 4)))
    print("записан %s (исходный %s не тронут)" % (out, src))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ctwsave.py", description="Редактор сохранения GTA Chinatown Wars "
                                 "(DS, EU) для порта на 3DS. Исходный файл не меняется.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("info", help="показать оба слота")
    p.add_argument("save")
    p.add_argument("-v", "--verbose", action="store_true", help="все миссии и дилеры")
    for name, hlp in (("trading", "пройти сюжет до 0x346 (открыть торговлю)"),
                      ("max", "все сюжетные миссии и всё для 100%%")):   # argparse formats help with %
        p = sub.add_parser(name, help=hlp)
        p.add_argument("save")
        p.add_argument("out")
        p.add_argument("--money", type=int, help="деньги (не больше 99 999 999)")
    p = sub.add_parser("money", help="только деньги")
    p.add_argument("save")
    p.add_argument("out")
    p.add_argument("money", type=int)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        if a.cmd == "info":
            info(a.save, a.verbose)
        else:
            if os.path.abspath(a.out) == os.path.abspath(a.save):
                raise SaveError("выходной файл должен отличаться от исходного")
            fn = {"trading": edit_trading, "max": edit_max, "money": edit_money}[a.cmd]
            write_edit(a.save, a.out, fn, a.money)
    except (SaveError, OSError) as e:
        print("ОТКАЗ: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
