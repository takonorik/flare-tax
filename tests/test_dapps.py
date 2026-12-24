"""
サービスごとの判定のテスト (通信なし・架空のウォレットと取引)。

実際のコントラクトのアドレスとイベントの形で小さな取引を組み立て、
分類から差分計上・決済損益までを通しで確かめる。
"""
from decimal import Decimal

import pytest

from flare_tax import dapps as d
from flare_tax.pipeline import build_result

ME = "0x" + "ab" * 20
OTHER = "0x" + "cd" * 20
ZERO = "0x" + "0" * 40
WFLR = "0x1d80c49bbbcd1c0911346656b529df9e5c2f783d"
FXRP = "0xad552a648c74d49e10027ab8a618a3ad4901c5be"
SFLR = "0x12e605bc104e93b45e1ad99f9e555f659051c2bb"
USDT0 = "0xe7cd86e13ac4309349f30b3435a9d337750fc82d"
TOKENS = {WFLR: ("WFLR", 18), FXRP: ("FXRP", 6), SFLR: ("sFLR", 18), d.FIRELIGHT: ("stXRP", 6), USDT0: ("USD₮0", 6),
          d.BANK: ("BANK", 18), d.WBANK: ("wBANK", 18), d.SWSFLR: ("sw-sFLR", 18)}
CHIP = "0xf764eece331cab7d7c451a3972e139b4645d6fe8"
FLOOR = "0x9a60488ffada402e7e8ccae2fb3b72c792bdfe8d"
TOKENS[CHIP] = ("engine_chip_WFLR", 18)
NPM = "0xee5ff5bc5f852764b5584d92a4d592a53dc527da"
STORE = "0x74da11b3bb05277cf1cd3572a74d626949183e58"
BOOK = "0xf76dc0d42a40e53021162521e5ac916aae2500b9"
E18, E6 = 10 ** 18, 10 ** 6


def topic(x):
    return "0x" + (f"{x:064x}" if isinstance(x, int) else x[2:].rjust(64, "0"))


class Chain:
    """架空の履歴。1回の tx() が1つの取引。"""

    def __init__(self):
        self.txs, self.transfers, self.internal, self.events, self.n = [], [], [], {}, 0

    def tx(self, to, method, value=0, moves=(), logs=(), native=(), sender=ME, name="", selector="0x12345678"):
        """moves: (トークン, 送り元, 送り先, 量)、logs: (イベント名, コントラクト, トピック, データ)、native: (送り元, 量) の内部送金。"""
        self.n += 1
        h, bn, ts = "0x" + f"{self.n:064x}", 1000 + self.n, f"2026-05-{self.n:02d}T00:00:00.000000Z"
        if sender == ME:
            self.txs.append({"hash": h, "block_number": bn, "timestamp": ts, "status": "ok", "result": "success", "value": str(value),
                             "fee": {"value": str(10 ** 15)}, "from": {"hash": ME}, "to": {"hash": to, "name": name}, "method": method,
                             "raw_input": selector + "0" * 64, "decoded_input": None})
        for i, (tok, a, b, v) in enumerate(moves):
            self.transfers.append({
                "transaction_hash": h, "block_number": bn, "timestamp": ts, "log_index": i, "method": method, "type": "token_transfer",
                "token": {"address_hash": tok, "symbol": TOKENS[tok][0], "name": TOKENS[tok][0], "decimals": str(TOKENS[tok][1]), "type": "ERC-20"},
                "total": {"value": str(v), "decimals": str(TOKENS[tok][1])}, "from": {"hash": a}, "to": {"hash": b}})
        for a, v in native:
            self.internal.append({"hash": h, "isError": "0", "callType": "call", "type": "call", "value": str(v), "timeStamp": str(1777593600 + 86400 * (self.n - 1)),
                                  "blockNumber": str(bn), "from": a, "to": ME})
        raw = [{"address": {"hash": c}, "topics": [d.topic_of(n)] + [topic(t) for t in tp],
                "data": "0x" + "".join(topic(w % 2 ** 256)[2:] for w in data)} for n, c, tp, data in logs]
        raw += [{"address": {"hash": t}, "topics": [d.TRANSFER, topic(a), topic(b)], "data": topic(v)} for t, a, b, v in moves]
        ev = d.decode_logs(raw)
        if ev:
            self.events[h] = {**ev, "ts": 1777593600 + 86400 * (self.n - 1), "bn": bn}
        return h

    def rows(self):
        newest = lambda xs: list(reversed(xs))
        return build_result(newest(self.txs), newest(self.transfers), newest(self.internal), ME, events=self.events)["rows"]


def brief(rows, *status):
    """状態で絞って (種類, コイン, 数量, 相手) の一覧にする (並びは問わない)。"""
    return sorted((r["action"], r["base"], Decimal(r["volume"]), r["counter"]) for r in rows
                  if r["status"] in status and not (r["action"] == "DEFIFEE" and not Decimal(r["volume"])))


# --- Firelight ---------------------------------------------------------------

def firelight(claimed):
    c = Chain()
    c.tx(d.FIRELIGHT, "redeem", moves=[(d.FIRELIGHT, ME, ZERO, 100 * E6)],
         logs=[("FlReq", d.FIRELIGHT, [ME, ME, ME], [7, 101 * E6, 100 * E6])])
    c.tx(d.FIRELIGHT, "claimWithdraw", moves=[(FXRP, d.FIRELIGHT, ME, claimed)],
         logs=[("FlClaim", d.FIRELIGHT, [ME], [claimed, 7])])
    return c


def test_firelight_swap_is_booked_when_received():
    rows = firelight(99 * E6).rows()  # 待っている間に減ることもあるので、受け取った量を使う
    assert brief(rows, "export") == [("SELL", "stXRP", 100, "FXRP")]
    sell = next(r for r in rows if r["status"] == "export")
    assert Decimal(sell["counter_volume"]) == 99 and sell["timestamp"].startswith("2026/05/02")
    assert not brief(rows, "review")


def test_firelight_claim_without_request_goes_to_review():
    c = firelight(99 * E6)
    c.events.pop(c.txs[0]["hash"])
    assert ("BUY", "FXRP", 99, "JPY") in brief(c.rows(), "review")


# --- V3 LP -------------------------------------------------------------------

def test_v3_fees_are_bonus_and_loss_is_fixed_on_close():
    c, pool, key = Chain(), "0x" + "11" * 20, 555
    c.tx(NPM, "mint", moves=[(WFLR, ME, pool, 100 * E18), (FXRP, ME, pool, 50 * E6)],
         logs=[("V3Inc", NPM, [key], [1000, 100 * E18, 50 * E6])])
    # 解除と受け取りを1つの取引で。元本は WFLR 80 / FXRP 60、手数料は WFLR 3 / FXRP 1
    c.tx(NPM, "multicall", moves=[(WFLR, pool, ME, 83 * E18), (FXRP, pool, ME, 61 * E6)],
         logs=[("V3Dec", NPM, [key], [1000, 80 * E18, 60 * E6]), ("V3Col", NPM, [key], [int(ME, 16), 83 * E18, 61 * E6])])
    rows = c.rows()
    assert brief(rows, "export") == [("BONUS", "FXRP", 1, "JPY"), ("BONUS", "FXRP", 10, "JPY"),
                                     ("BONUS", "WFLR", 3, "JPY"), ("LOSS", "FLR", 20, "JPY")]
    assert not brief(rows, "review")


def test_v3_collect_only_is_fee():
    c, pool = Chain(), "0x" + "11" * 20
    c.tx(NPM, "mint", moves=[(WFLR, ME, pool, 100 * E18), (FXRP, ME, pool, 50 * E6)],
         logs=[("V3Inc", NPM, [9], [1000, 100 * E18, 50 * E6])])
    c.tx(NPM, "multicall", moves=[(WFLR, pool, ME, 2 * E18)], logs=[("V3Col", NPM, [9], [int(ME, 16), 2 * E18, 0])])
    rows = c.rows()
    assert brief(rows, "export") == [("BONUS", "WFLR", 2, "JPY")]


# --- Perps -------------------------------------------------------------------

def perps(*settle):
    c = Chain()
    c.tx(BOOK, "submitOrder", moves=[(FXRP, ME, STORE, 100 * E6)])
    c.tx(BOOK, "executeOrders", sender=OTHER, **{"moves": settle[1], "logs": settle[0]})
    return c.rows()


def test_perps_settlement_is_realized_pnl_only():
    dec = [0] * 11
    dec[9], dec[10] = 2 * E6, 30 * E6           # 決済手数料 2、損益 +30
    fee = [0, 2 * E6, 0, 0, 0, 0, 0]            # この注文の手数料 = 決済分だけ (建てた時の分は無い)
    rows = perps([("PerpDec", BOOK, [1, ME, FXRP], dec), ("PerpFee", BOOK, [1, ME, FXRP], fee)], [(FXRP, STORE, ME, 128 * E6)])
    assert brief(rows, "export") == [("MARGINGAIN", "FXRP", 28, "JPY")]
    assert not brief(rows, "review")            # 証拠金の出し入れは出さない


def test_perps_liquidation_loses_margin():
    rows = perps([("PerpLiq", BOOK, [ME, FXRP], [0, 0, 0, 98 * E6, 0, 0, 0, 0])], [])
    assert brief(rows, "export") == [("MARGINLOSS", "FXRP", 98, "JPY")]


# --- Flamix ------------------------------------------------------------------

@pytest.mark.parametrize("second_margin", [100, 40])
def test_flamix_pairs_close_with_latest_margin(second_margin):
    """旧版は同じポジション番号を使い回す。決済は直前の証拠金と組にする。"""
    c, open_topic = Chain(), [77]
    for margin, back in ((100, 130), (second_margin, 10)):
        c.tx("0x" + "22" * 20, "traderRequest_openNewPosition", value=1, moves=[(CHIP, ME, FLOOR, margin * E18)],
             logs=[("FlxOpen", FLOOR, open_topic, [0] * 5)])
        close = [margin * E18] + [0] * 8 + [back * E18]
        c.tx(FLOOR, "settle", sender=OTHER, moves=[(CHIP, FLOOR, ME, back * E18)], logs=[("FlxClose", FLOOR, [77, ME], close)])
    rows = c.rows()
    assert brief(rows, "export") == [("MARGINGAIN", "WFLR", 30, "JPY"), ("MARGINLOSS", "WFLR", second_margin - 10, "JPY")]
    assert not brief(rows, "review")


# --- FlareBank ---------------------------------------------------------------

def test_flarebank_sale_then_withdraw_with_dividend():
    c = Chain()
    c.tx(d.BANK, "sell", moves=[(d.BANK, ME, ZERO, 100 * E18)], logs=[("BankSell", d.BANK, [ME], [100 * E18, 40 * E18])])
    c.tx(d.BANK, "withdraw", moves=[(WFLR, d.BANK, ME, 45 * E18)])
    # 売却で受け取りが決まった 40 は売却で計上済み。残りの 5 が配当
    assert brief(c.rows(), "export") == [("BONUS", "WFLR", 5, "JPY"), ("SELL", "BANK", 100, "WFLR")]


# --- 包んだだけのトークン -----------------------------------------------------

def test_wrapped_token_is_skipped():
    c = Chain()
    c.tx(d.SWSFLR, "deposit", moves=[(SFLR, ME, d.SWSFLR, 10 * E18), (d.SWSFLR, ZERO, ME, 10 * E18)])
    rows = c.rows()
    assert not brief(rows, "export", "review")


# --- Vault -------------------------------------------------------------------

def vault(address, back):
    TOKENS[address] = ("vaultShare", 6)
    c = Chain()
    c.tx(address, "deposit", moves=[(FXRP, ME, address, 100 * E6), (address, ZERO, ME, 90 * E6)])
    c.tx(address, "redeem", moves=[(address, ME, ZERO, 90 * E6), (FXRP, address, ME, back * E6)])
    return c.rows()


INSTANT, QUEUED = "0xf383883a46a5066880dc44d736fecd33dffa887d", "0x34f90dfa0f1b2f691ee3a3a87954f8d282193c16"


@pytest.mark.parametrize("address,back,expected", [
    (INSTANT, 105, [("BONUS", "FXRP", 5, "JPY")]), (INSTANT, 97, [("LOSS", "FXRP", 3, "JPY")]),
    (QUEUED, 105, [("BONUS", "FXRP", 5, "JPY")]), (QUEUED, 97, []),  # 後日受け取る方式は、残りがまだ届くかもしれないので差損を決めない
])
def test_known_vault_uses_difference(address, back, expected):
    rows = vault(address, back)
    assert brief(rows, "export") == expected
    assert not brief(rows, "review")


def test_oxenflow_earn_is_paid_by_inner_vault():
    """Oxenflow の Earn は、預けた証明を返したあと、原資産が中身の Upshift の Vault から直接届く。"""
    earn, inner = "0xd764d1fafc35752f13fbe9a93441bedf990ded67", "0x373d7d201c8134d4a2f7b5c63560da217e3dea28"
    TOKENS[earn] = ("OEFXRP", 6)
    c = Chain()
    c.tx(earn, "deposit", moves=[(FXRP, ME, earn, 100 * E6), (earn, ZERO, ME, 98 * E6)])
    c.tx(earn, "requestRedeem", moves=[(earn, ME, ZERO, 98 * E6)])
    assert not brief(c.rows(), "export", "review")
    c.tx(earn, "claim", moves=[(FXRP, inner, ME, 103 * E6)])
    assert brief(c.rows(), "export") == [("BONUS", "FXRP", 3, "JPY")]
    assert not brief(c.rows(), "review")


@pytest.mark.parametrize("router,dex", [("0x090353bae8e39fa6eec23ab61dbded88e1bba121", "Oxenflow"),
                                        ("0x198fc70dfe05e755c81e54bd67bff3f729344b9b", "LI.FI")])
def test_swap_windows_are_named(router, dex):
    c = Chain()
    c.tx(router, "swap", moves=[(FXRP, ME, router, 10 * E6), (USDT0, router, ME, 20 * E6)])
    row = next(r for r in c.rows() if r["status"] == "export" and r["action"] in ("BUY", "SELL"))
    assert row["comment"].startswith(f"[{dex}] Swap")


def test_lifi_swap_and_bridge_goes_to_review():
    """交換してから別チェーンへ送る取引は、FLR だけを送っても手数料とみなさず、出力不要とも案内しない。"""
    lifi = "0x198fc70dfe05e755c81e54bd67bff3f729344b9b"
    c = Chain()
    c.tx(lifi, "swapAndStartBridgeTokensViaStargate", value=100 * E18)
    rows = c.rows()
    assert brief(rows, "review") == [("SELL", "FLR", 100, "JPY")]
    assert not brief(rows, "export")
    assert not any("出力不要" in r["comment"] for r in rows if r["status"] == "review")


@pytest.mark.parametrize("back,review", [(98, []), (103, [("BUY", "FXRP", 3, "JPY")])])
def test_derive_collateral_is_not_income(back, review):
    """Derive への証拠金の出し入れは損益にしない。オプションの損益が入っていないことは案内する。"""
    c = Chain()
    c.tx(d.DERIVE_BRIDGE, "send", value=E18, moves=[(FXRP, ME, d.DERIVE_BRIDGE, 100 * E6)])
    c.tx(OTHER, "lzReceive", sender=OTHER, moves=[(FXRP, d.DERIVE_BRIDGE, ME, back * E6)])
    rows = c.rows()
    assert brief(rows, "export") == [("SENDFEE", "FLR", 1, "JPY")]
    assert [(a, b, v, k) for a, b, v, k in brief(rows, "review") if b == "FXRP" and v] in (review, [("BONUS",) + r[1:] for r in review])
    assert not any("BONUS" == r["action"] and r["status"] == "export" for r in rows)


def test_merkl_claim_stays_in_review():
    from flare_tax.postprocess import MERKL_DISTRIBUTOR as M
    c = Chain()
    c.tx(M, "claim", name="Distributor", moves=[(FXRP, M, ME, 5 * E6)])
    assert not brief(c.rows(), "export")
    assert [r["comment"][:7] for r in c.rows() if r["status"] == "review"] == ["[Merkl]"]


def test_blazeswap_pair_multicall_is_reward():
    """BlazeSwap のペアを直接呼ぶ multicall で WFLR だけを受け取るのは、LP のデリゲート報酬・FlareDrop。"""
    pair = "0x" + "66" * 20
    c = Chain()
    c.tx(pair, "multicall", name="BlazeSwapPair", moves=[(WFLR, "0x" + "67" * 20, ME, 4 * E18)])
    assert brief(c.rows(), "export") == [("BONUS", "WFLR", 4, "JPY")]
    c = Chain()  # 別のトークンも一緒に戻るなら、LP の解除かもしれない
    c.tx(pair, "multicall", name="BlazeSwapPair", moves=[(WFLR, pair, ME, 4 * E18), (FXRP, pair, ME, 2 * E6)])
    assert not brief(c.rows(), "export")


def test_earnflr_queue():
    earn, vault_ = "0x0c1d082d6e485be3a53ae42a6ef4f0de147bbc79", "0x74e3840c9168785c213bd8077119a0a1d0cf42dd"
    TOKENS[earn] = ("EarnFLR", 18)
    c = Chain()
    c.tx(OTHER, "deposit", moves=[(WFLR, ME, OTHER, 100 * E18), (earn, ZERO, ME, 99 * E18)])
    c.tx(vault_, "requestRedeem", moves=[(earn, ME, vault_, 99 * E18)])
    assert not brief(c.rows(), "export", "review")
    c.tx(vault_, "processAllClaimsByDate", sender=OTHER, moves=[(WFLR, vault_, ME, 101 * E18)])
    assert brief(c.rows(), "export") == [("BONUS", "WFLR", 1, "JPY")]


def test_unknown_vault_goes_to_review():
    rows = vault("0x" + "33" * 20, 105)
    assert not brief(rows, "export")
    assert brief(rows, "review")


# --- そのほか ------------------------------------------------------------------

def test_receive_only_is_not_assumed_to_be_reward():
    c = Chain()
    c.tx("0x" + "44" * 20, "0x5111530b", moves=[(FXRP, "0x" + "44" * 20, ME, 5 * E6)], name="Something")
    rows = c.rows()
    assert not brief(rows, "export")
    assert brief(rows, "review") == [("BUY", "FXRP", 5, "JPY")]


def test_same_token_back_is_not_a_swap():
    zap = "0x" + "55" * 20
    c = Chain()
    c.tx(zap, "zapIn", moves=[(FXRP, ME, zap, 50 * E6), (FXRP, zap, ME, 1 * E6)])
    rows = c.rows()
    assert not brief(rows, "export")
    assert brief(rows, "review") == [("SELL", "FXRP", 49, "JPY")]


def test_wrong_explorer_names_are_corrected():
    """エクスプローラーは、よく使う関数に無関係な名前を付けて返すことがある。"""
    from flare_tax.protocols import normalize_method
    for sel, right in (("0xa9059cbb", "transfer"), ("0x2e1a7d4d", "withdraw"), ("0x095ea7b3", "approve")):
        tx = {"method": "watch_tg_invmru_abc", "raw_input": sel + "0" * 128}
        normalize_method(tx)
        assert tx["method"] == right


def test_margin_rows_have_no_price():
    row = next(r for r in perps([("PerpLiq", BOOK, [ME, FXRP], [0, 0, 0, 98 * E6, 0, 0, 0, 0])], []) if r["action"] == "MARGINLOSS")
    assert (row["price"], row["counter"], row["fee"], row["fee_ccy"]) == ("", "JPY", "0", "JPY")


def test_events_survive_history_file():
    """取引の記録 (events) は履歴ファイルに保存して、2回目は取り直さない。"""
    from flare_tax import history as hist
    ev = firelight(99 * E6).events
    blob = hist.pack({ME: {"flr_txs": [], "token_transfers": [], "extras": {"events": ev}}})
    assert hist.unpack_full(blob)[0][ME]["extras"]["events"] == ev
