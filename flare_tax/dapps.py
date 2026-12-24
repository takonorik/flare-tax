"""
dApp ごとの判定のうち、トークンの出入りだけでは決まらないもの。

出入りの行 (受け取り・送付) に加えて、コントラクトが出したイベント (取引ログ) を使う。
  decode_logs   … ログから、判定に使うイベントと転送だけを取り出す (取得時に呼び、履歴ファイルにも残す)
  needs_logs    … 自分の取引のうち、ログを取りに行くもの
  USER_LOGS     … 他人 (キーパーやボット) の取引の中で起きるので、ウォレット名で探しに行くイベント
  prepare       … 取引をまたぐ計算 (V3 の元本、Firelight の申請と受取、Flamix の証拠金) を先に済ませる
  HANDLERS      … (matcher, handler)。protocols.PROTOCOL_HANDLERS より先に評価する
  margin_rows   … Perps の決済損益 (取引の出入りとは別に作る行)

方針: 決められないものは推測で出力せず、要確認 (review) にする。
"""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from .helpers import JST, WFLR_ADDRESS, ZERO_ADDRESS, format_decimal, format_units, ratio_str

# ---------------------------------------------------------------------------
# アドレス (すべて小文字)
# ---------------------------------------------------------------------------

# V3 型のポジションマネージャー (LP が NFT で表されるもの) → DEX 名
NPMS = {
    "0xd9770b1c7a6ccd33c75b5bcb1c0078f46be46657": "Enosys",
    "0xee5ff5bc5f852764b5584d92a4d592a53dc527da": "SparkDEX",
    "0x49be8aa6c684b15e0c5450e8fa0b16bec1435596": "SparkDEX",
    "0x9f15ebb32fa4438788f09fed2842eb95e6d81be8": "Nexapia",
    "0xdab2b42562ac1516a0cc222ed2e5d4c54f26a7ca": "Nexapia",
    "0x73b19fe073ab6c6a465cfd399ed869b8fac2f96c": "Nexapia",
    "0xc54888ca2c02db82863f667b46f20428d3ba88c9": "Nexapia",
    "0xf2306a97d883addfaa2d72d7ee5539383e56ba12": "Nexapia",
    "0xc58241f24c7639928f0e6b4b19ff2582f1d20a46": "Nexapia",
    "0xd5ecc989333fe203c3bc5527bb89dc72d938e12c": "Nexapia",
    "0xe7dfb41f61e16c74fd8c201f788739467d66957b": "Nexapia",
    "0xfa91f48c0be14ed2332276ae705dc70fd3f14b3a": "SparkDEX",  # 旧版
    "0xce6dfa51dcb3d721c98360fd11414bf2066eb40f": "SparkDEX",  # 旧版
    "0x9bd490113a249c81d0bea52d677134f5e87c0d60": "LineHub",
}

FIRELIGHT = "0x4c18ff3c89632c3dd62e796c0afa5c07c4c1b2b3"
MORPHO_BUNDLER = "0xb371cfee69984d1f3447d49217889c7388ba2027"
CLAIM_SETUP = "0xd56c0ea37b848939b59e6f5cda119b3fa473b5eb"

# SparkDEX Perps (コントラクトが3世代ある。イベントの形は共通)
PERPS_TRADE = {
    "0x641ca9819f39e9c853ef846658dc92e72ce5dda1", "0xf76dc0d42a40e53021162521e5ac916aae2500b9",  # OrderBook
    "0xcfd351b9c57e4c14e7f41effc7ff000401ac5cd9", "0x0d59962e4fc41a09b73283d1a0bf305db1237c48",  # PositionManager
    "0xe9dd1644db3726815d528b1dde92dd9c5659873a", "0x8ebe8d5f65fee1b43d64cb9e1935663edb9408af",  # 旧版 (〜2025-08)
}
PERPS_STORES = {"0x910b51ea34aa5126bb49f37b41c7b0bfd11d7701", "0x74da11b3bb05277cf1cd3572a74d626949183e58",
                "0xf59b51cb430736e0f344b0101b23981deae10968"}

# Flamix (Lynx のエンジン)。チップは預けた資産と 1対1 なので、元の資産として扱う
_FXRP = ("FXRP", "0xad552a648c74d49e10027ab8a618a3ad4901c5be")
_USDT0 = ("USD₮0", "0xe7cd86e13ac4309349f30b3435a9d337750fc82d")
_SFLR = ("sFLR", "0x12e605bc104e93b45e1ad99f9e555f659051c2bb")
_STXRP = ("stXRP", FIRELIGHT)
_WFLR = ("WFLR", WFLR_ADDRESS)
FLAMIX_CHIPS = {
    "0xf764eece331cab7d7c451a3972e139b4645d6fe8": _WFLR,
    "0x695b696e80f6f7137731ef509d64023f17550ece": _FXRP,
    "0x23011e38addd5da64ab8ad940ee6219095e39382": _SFLR,
    "0x7e1c6870be30c1f8216f0187c7f181c13c52977a": _USDT0,
    "0x4d131a30ae842b3290651eed58466a0bc0ac6fd1": _STXRP,
    # 旧版
    "0xc87c523964f20ebda30dea111f9748e682e801ef": _WFLR,
    "0x101a2acf09d6ee450d3828824336a69a635f615f": _SFLR,
}
# 証拠金を預ける先 (新・旧)
FLAMIX_FLOORS = {"0x9a60488ffada402e7e8ccae2fb3b72c792bdfe8d", "0x37792eecfa985d0b00a51864c970e7df406aa868"}
FLAMIX_POOLS = {  # 流動性プール (= プールのシェアトークン lx…)
    "0x93e9b41f3906472cc83bb9bb826648d20a94b929": "WFLR",
    "0x0fe9cd465a7e7250489a64e099632560bce445db": "sFLR",
    "0xe9a1b26c8a36bac235a608d2f1f248ab65a23525": "FXRP",
    "0xb9656529c75563ab158be4b1d2c71f4e6ac4925e": "USD₮0",
    "0xe69baac97591ab53efee4903000a8995ed246a97": "stXRP",
    # 旧版
    "0x8b766e70cfb942e9e3524003ad08e0178feef3d9": "WFLR",
    "0x74466783d378a99f7dbf34131dfa2bb68bb0f4ec": "sFLR",
}

BANK = "0x194726f6c2ae988f1ab5e1c943c17e591a6f6059"
WBANK = "0x9f1a66a34a8b2768dddeb49da99e6161d0d2dd87"
SWSFLR = "0xb9003d5bed06afd570139d21c64817298dd47ec1"

# ラップドトークン (中身と 1対1)。中身のトークンとして扱う
WRAPPED = {SWSFLR: _SFLR, WBANK: ("BANK", BANK)}

# esトークン (xSPRK / KII) の解除の受け取り → 元のトークン
FINALIZE = {
    "0xb5dc569d06be81eb222a00cee810c42976981986": ("[SPRK Staking]", "SPRK", "xSPRK"),
    "0xd38220cff996a73e9110aaca64e02d581b83a0cd": ("[Kii]", "JOULE", "KII"),
}

# 預かり証 (シェアトークン) を発行する Vault・レンディング。差分計上する。
# アドレス → (サービス名, シェアの名前, 引き出しが後日になるか, 原資産をやり取りするほかのアドレス)
SHARE_VAULTS = {
    "0x34f90dfa0f1b2f691ee3a3a87954f8d282193c16": ("Bizantine", "bizFXRP", True, ()),
    "0xb7c1c8f7191c7d76b5c6650a6fb20f6f8027bf0d": ("Bizantine", "bizUSDT0", True, ()),
    "0xadaaffe472099542c041fa277656bb5c1725fbb6": ("StratEx", "stratFLR", False, ()),
    "0xf383883a46a5066880dc44d736fecd33dffa887d": ("StratEx", "stratFXRP", False, ()),
    "0xfe2907dfa8db6e320cdbf45f0aa888f6135ec4f8": ("Clearpool", "cUSDX", False, ()),
    "0x87b09be7a253c2af187c9af17cdedceaf4a9780e": ("Lodestar", "lodUSDT0", False, ()),
    "0x6420a613e936602ca3f1ad5680b3f4d47d473bf1": ("Spectra MetaVault", "gamisXRP", True, ()),
    # Teralend (Compound 型)。預け入れ・引き出し分だけ。借入は別に扱う
    "0x02350987093a804556d65be52063e85eaf80c806": ("Teralend", "tFLR", False, ()),
    "0x0abca7776d419dbc1e5548df25748b7463f6428e": ("Teralend", "tsFLR", False, ()),
    "0x5b685f1ed80d2ed16667ce5bd3db884d29964797": ("Teralend", "tUSDT0", False, ()),
    "0xe0fd00bb4a4938dacee59d814e9d346854721fa3": ("Teralend", "tWETH", False, ()),
    "0x7003bbe5e1ace5dee22992d2a643f7de0daaae6e": ("Teralend", "tUSDC.e", False, ()),
    "0x7fa5559a01dc358e9bc9a2aa10300ba229ff3c7e": ("Teralend", "tflrETH", False, ()),
}
for _a, _s in (
    ("0x98d65d017e766a19a29664963ff19979083c651c", "acUSDT0"), ("0x87f675b6b243bc2d618b7ff326419a989f320a39", "acUSDT0"),
    ("0xca88027c006372e7fff73b4bf322b7d027c113af", "acUSDT0"), ("0x428a02301768dab2cb9cb8a02ba66ab0f75293fb", "acUSDT0"),
    ("0xf7a9540b6b4af2643c596065db9beb0300b9b4fc", "acUSDT0"),
    ("0xe050d09bd7281ea4c55765882d64121117b9e262", "ac6FXRP"), ("0x1e171f520acb0f1d55bfdfcbbbd5458974d36a5f", "ac6FXRPv3"),
    ("0x9a12383a90bc02d81112e7b2eb57b905e19f0870", "ac12FXRP"), ("0xb60dfcc41ebbe7a9b70c88685766b7b4b020f361", "ac12FXRPv3"),
    ("0xd8b6faf067e501fcb0d79abec7f2456fb32cb6cf", "acs6FLRv2"), ("0x8c912fa7978d37d21196512dd0c565b0690fc997", "acs12FLRv2"),
    ("0xa67f2ac4256964cdeb439642f80b279ba3986d1e", "ac12sFLRv3"), ("0x73d16f08ebe25b0852b312464f5900d0ad7a3b17", "ac6sFLRv3"),
    ("0xf50626e85601433bb194467671e1c29fe8a15bce", "acs6FLR"), ("0x40c891a1da4c68a81db9be925b27533db6bcc31f", "acs6FLR"),
    ("0xb16eac80c0bd146bf60592bdaf7f38b5013d4418", "acs6FLR"), ("0x17c0b65034eb10fe4d38dd5f4ed13a620c6ee409", "acs12FLR"),
    ("0x54ec13500288b795f029d5971a6ae3ff97c9a05d", "acs12FLR"), ("0x62d6ff08b74cc30324a35501d0a209d817718fc7", "acs12FLR"),
    ("0x1529828d271285ac60ff23afcb4dc70a5d98a971", "acsFLR"), ("0x836eaf67801937ca310864848a936ced8a7e60e1", "acsFLR"),
):
    SHARE_VAULTS[_a] = ("Accumora", _s, False, ())
# Oxenflow の Earn: 中身は Upshift / Monarq の Vault。後日の受け取りは中身の Vault から直接届くので、同じプールとして扱う
for _a, _p in (("0xd764d1fafc35752f13fbe9a93441bedf990ded67", "Upshift"), ("0x6a99e313dd7ebf7cae96db6b191e04b93b85dd72", "Upshift"),
               ("0x533699f7cd42f2e4e3fbed90864e1fc4367ceb41", "Upshift"), ("0xfac052896efdfd10611e9590a336ba731418e19a", "MXRPY")):
    SHARE_VAULTS[_a] = (_p, "FXRP", True, ())

# Derive の FXRP 用ブリッジ (docs.derive.xyz の Custom Bridges に載っている Flare 側の窓口)
DERIVE_BRIDGE = "0x8f8c29b0271d4c60435daf148df4a84edcb21c98"
LODESTAR_BOOK = "0x9b479f47ef25e0ed2134f38d3c4e1022a8695ed8"

# 同じトークンを預けて、同じトークンが戻る場所 (ステーキング・ロック・注文用の保管庫)。
# 預けた分までの戻りはスキップ、それを超えた分は理由が分からないので要確認
LOCKERS = {
    "0x988e94a0aefb1fcdc0c4d44ddba103c5d4c6c6b0": "Enosys Farm",
    "0x7eb8ceb0f64d934a31835b98eb4cbab3ca56df28": "Enosys Farm",
    "0x31bf74580ad232220c09829ec29168a00a877f42": "TheCellar Farm",
    "0x388f64cf9711c171647703ea8bdf9b1a82aa5a8a": "Team Finance",
    "0xcee8cd002f151a536394e564b84076c41bbbcd4d": "Raindex",
    "0xaa3b14af0e29e3854e4148f43321c4410db002bc": "Raindex",
    "0x4f4527919da654c1718ca6ef194f6547226685f6": "Raindex",
}
PREDICTION_MARKET = "0x2fdda72e1776c3579ed3d80fd6c43011432ff5da"

# 発行・償還が 1:1 の交換 (Swap) でよいと確認済みのトークン (LST は LST_MAP 側)
SWAP_MINTS = {
    "0x4bc23421a10deeeae67d5db822e5c3f20171322a",  # hpFLR (Mana)
    "0x1171e5db00e992d42f43a0e8d271fbf999cfd380",  # xBOOST (TheCellar)
    "0x02b203690b0d9d0a03f28bdf7794d95da01cb68c",  # cKOBAN (比率が増えていく LST 型)
    "0x19831cfb53a0dbead9866c43557c1d48dff76567",  # cysFLR (Cyclo)
    "0x0eb1dfc9f47f48b75deb8de45549ba017d6663c5",  # cyFXRP (Cyclo)
    "0x4e0f70ddc3b507ae69dda9448574153f28bada55",  # PUNZI-FLR
}

# ---------------------------------------------------------------------------
# イベント
# ---------------------------------------------------------------------------

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TOPICS = {
    # V3 型 LP
    "0x3067048beee31b25b2f1681f88dac838c8bba36af25bfb2b7cf7473a5847e35f": "V3Inc",   # liquidity, amount0, amount1
    "0x8a82de7fe9b33e0e6bca0e26f5bd14a74f1164ffe236d50e0a36c3ea70f2b814": "V3IncA",  # 希望量, liquidity, amount0, amount1, pool
    "0x26f6a048ee9138f2c0ce266f322cb99228e8d619ae2bff30c67f8dcf9d2377b4": "V3Dec",
    "0x40d0efd1a53d60ecbf40971b9daf7dc90178c3aadc7aab1765632738fa8b8f01": "V3Col",   # recipient, amount0, amount1
    # Firelight
    "0x4c948e0796277db886e0e3cc43f49c0d3096770520db8b66a179269a2f02b97d": "FlReq",   # period, assets, shares
    "0xa7952fcf1aa05ca494ca81b36018d749ac933a4f76e87ccdcd31cc6a202a785e": "FlClaim",  # assets, period
    # Morpho
    "0xedf8870433c83823eb071d3df1caa8d008f12f6440918c20d75a3602cda30fe0": "MSupply",
    "0xa3b9472a1399e17e123f3c2e6586c23e504184d504de59cdaa2b375e880c6184": "MSupplyCol",
    "0xa56fc0ad5702ec05ce63666221f796fb62437c32db1aa1aa075fc6484cf58fbf": "MWithdraw",
    "0xe80ebd7cc9223d7382aab2e0d1d6155c65651f83d53c8b9b06901d167e321142": "MWithdrawCol",
    "0x570954540bed6b1304a87dfe815a5eda4a648f7097a16240dcd85c9b5fd42a43": "MBorrow",
    "0x52acb05cebbd3cd39715469f22afbf5a17496295ef3bc9bb5944056c63ccaa09": "MRepay",
    # 市場での交換 (V3 / Algebra / V2)
    "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67": "Swap",
    "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822": "Swap",
    # SparkDEX Perps
    "0xc431af8761c8199c69268294a7415378f5f3e957308a720d74d130fa52eefbf9": "PerpDec",
    "0x894e9ceed39bdb33f7fa55667a04cc32a5f52996487b18431f48f38e9cee9ace": "PerpLiq",
    "0xb0d9c49a53a71bcf81529cf7549e96b929109c36cec9fe2e7fa8dbae4fc1ef87": "PerpFee",
    "0x9b30670e10e668d07f408f3125c761f998f3a9ce3c9775a29647756c3f038d86": "LpOrder",   # 種類, 量, 最低量, 実行手数料
    "0x7ffce3199c8273ece91032d8f943315778e942eff22f8f7d8a7da972073a58b1": "PerpCancel",
    "0xae04f501857d63b8ca31ec171decfe6513ab9113a08210fc4acc3403190e0df9": "LpOut",
    # Flamix
    "0x835de04f5a930b169d6564c8f1c5f91f89abd9ea026b7488c94452abb900cc74": "FlxOpen",
    "0xabd7725cc4e772d19c08344ff52fe389227a111b190576195fb007bcdf84dd3c": "FlxOpen",
    "0xb21f813c247f0b33a494a91f6ce2775e44bbfa407565c53b88b89d844994ebb3": "FlxOpen",
    "0xccc12f5cdb562d6d60967fe36fdbd2be4096a405a5ecd201aa274d3b4e74706a": "FlxClose",
    # FlareBank
    "0x623b3804fa71d67900d064613da8f94b9617215ee90799290593e1745087ad18": "BankBuy",
    "0xdd73686403cf2d37d399d32aa0be7cc16f739561af09f5ddf2ccdc238a794e98": "BankSell",
    "0x18a5ed48bb0a697c64a5aef8f28cec1f29ab01da27a45c5f835099781ef1ea46": "BankWrap",
    "0xe8e8d3915b94f03b4f3342716334ae94bd6f36775da7b263c908889b93d0574b": "BankUnwrap",
    # xSPRK / KII の解除
    "0x0da072ebd7a5649099f43a3776eb0cda17aca79426ee9f28aae203f5dfa04eda": "Finalize",
    # 委任用アカウント・報酬の受取先
    "0x067334ffa267058baddf27c0e52daca24c08c44f73b07e5b84d551cb2c488235": "PdaNew",
    "0x6b14bb02864915d8be387126f50c6f28c13dd4c78186a44c349b449e0127677f": "PdaNew",
    "0xe2545a40deb08fdd272a905111e915edfcdd5a17e89efe28afe7c4bf266a3691": "PdaOut",
    "0x06f77960d1401cc7d724b5c2b5ad672b9dbf08d8b11516a38c21697c23fbb0d2": "RewardTo",
}
_TOPIC = {}
for _t, _n in TOPICS.items():
    _TOPIC.setdefault(_n, _t)
# 転送も一緒に残す必要があるイベント (量からトークンを割り出す)
_WITH_TRANSFERS = {"V3Inc", "V3IncA", "V3Dec", "V3Col", "MSupply", "MSupplyCol", "MWithdraw", "MWithdrawCol",
                   "MBorrow", "MRepay", "FlxOpen"}

# 他人の取引の中で起きるイベント → [(イベント, ウォレットが入るトピックの位置)]。
# 出すコントラクトは版ごとに違うので指定せず、使ったことのあるサービスの分だけ探す
USER_LOGS = {
    "perps": [("PerpDec", 2), ("PerpLiq", 1), ("PerpFee", 2), ("LpOut", 1), ("PerpCancel", 2)],
    "flamix": [("FlxClose", 2)],
}


def topic_of(name: str) -> str:
    return _TOPIC[name]


def _words(data: str) -> list:
    d = (data or "")[2:]
    return [int(d[i:i + 64], 16) for i in range(0, len(d) - 63, 64)]


def _addr(topic) -> str:
    return "0x" + f"{topic:064x}"[-40:] if isinstance(topic, int) else "0x" + topic[-40:].lower()


def _signed(x: int) -> int:
    return x - (1 << 256) if x >= 1 << 255 else x


def decode_logs(logs: list) -> dict:
    """
    取引ログ (Blockscout v2 / v1 どちらの形でも) から、判定に使う分だけを
    {"l": [[名前, コントラクト, [トピック…], [データ…]]], "t": [[トークン, 送り元, 送り先, 量]]} にする。
    無ければ空の辞書。
    """
    out, transfers = [], []
    for log in logs or []:
        topics = [t for t in (log.get("topics") or []) if t]
        if not topics:
            continue
        t0 = topics[0].lower()
        a = log.get("address")
        a = ((a or {}).get("hash") if isinstance(a, dict) else a or "").lower()
        if t0 == TRANSFER and len(topics) == 3:
            w = _words(log.get("data"))
            if w and w[0]:
                transfers.append([a, _addr(topics[1]), _addr(topics[2]), w[0]])
            continue
        name = TOPICS.get(t0)
        if name == "Swap":
            if not any(e[0] == "Swap" for e in out):
                out.append(["Swap", a, [], []])
        elif name:
            out.append([name, a, [int(t, 16) for t in topics[1:]], _words(log.get("data"))])
    if all(e[0] == "Swap" for e in out):
        return {}
    ev = {"l": out}
    if any(e[0] in _WITH_TRANSFERS for e in out):
        ev["t"] = transfers
    return ev


def _to(tx: dict) -> str:
    return ((tx.get("to") or {}).get("hash") or "").lower()


REWARD_CONTRACTS = ("RewardManager", "FtsoRewardManager", "FtsoRewardManagerProxy", "ValidatorRewardManager",
                    "DistributionToDelegators")


def is_npm(tx_to: dict) -> bool:
    return "NonfungiblePositionManager" in ((tx_to or {}).get("name") or "") \
        or ((tx_to or {}).get("hash") or "").lower() in NPMS


_LOG_TO = ({FIRELIGHT, MORPHO_BUNDLER, CLAIM_SETUP, BANK, WBANK} | PERPS_STORES | set(FINALIZE))


def needs_logs(tx: dict, moved: set) -> bool:
    """この (自分の) 取引のログを取りに行くか。moved: 自分のトークンか FLR が動いた取引のハッシュ (小文字)。"""
    if tx.get("status") != "ok" or not tx.get("to"):
        return False
    to = _to(tx)
    if to in FINALIZE:
        return "finalizeRedeem" in (tx.get("method") or "") or (tx.get("raw_input") or "").startswith("0xaff6cbf1")
    if to in _LOG_TO or is_npm(tx["to"]):
        return True
    # 報酬を claim したのに何も届いていない = 受取先が別のアドレス
    return ((tx["to"].get("name") or "") in REWARD_CONTRACTS and "claim" in (tx.get("method") or "").lower()
            and (tx.get("hash") or "").lower() not in moved)


def flamix_opens(transfers: list, wallet: str) -> set:
    """Flamix に証拠金を預けた取引 (代理のコントラクトやボットが出した取引もある)。どのポジションの分かをログで調べる。"""
    return {(t.get("transaction_hash") or t.get("tx_hash") or "").lower() for t in transfers
            if ((t.get("token") or {}).get("address_hash") or "").lower() in FLAMIX_CHIPS
            and ((t.get("from") or {}).get("hash") or "").lower() == wallet.lower()
            and ((t.get("to") or {}).get("hash") or "").lower() in FLAMIX_FLOORS}


def user_log_groups(txs: list, transfers: list) -> list:
    """USER_LOGS のうち、このウォレットが使ったサービスの分だけを返す。"""
    seen = {_to(t) for t in txs}
    toks = set()
    for t in transfers:
        seen |= {((t.get(k) or {}).get("hash") or "").lower() for k in ("from", "to")}
        toks.add(((t.get("token") or {}).get("address_hash") or "").lower())
    out = []
    if seen & (PERPS_TRADE | PERPS_STORES):
        out.append("perps")
    if toks & set(FLAMIX_CHIPS):
        out.append("flamix")
    return out


def merge_events(own: dict, found: dict) -> dict:
    """自分の取引のログ (own) と、ウォレット名で探したイベント (found。時刻 ts とブロック bn 付き) を合わせる。"""
    names = {n for g in USER_LOGS.values() for n, _ in g}
    out = {h: ev for h, ev in own.items() if ev}
    for h, ev in found.items():
        base = out.get(h) or {}
        out[h] = {**base, **ev, "l": [e for e in base.get("l", ()) if e[0] not in names] + ev["l"]}
    return out


def delegation_accounts(events: dict, wallet: str) -> list:
    """このウォレットの委任用アカウント (PDA)。報酬がここに届き、後で引き出す。"""
    out = []
    for ev in events.values():
        for name, a, _t, w in _events(ev, "PdaNew", "PdaOut"):
            pda = a if name == "PdaOut" else _addr(w[1]) if _wallet_is(w[0], wallet) else None
            if pda and pda not in out:
                out.append(pda)
    return out


def reward_recipients(events: dict, wallet: str) -> set:
    """自分が claim した報酬のうち、別のアドレスに届いたものの受取先。"""
    return {_addr(t[2]) for ev in events.values() for _, _a, t, _w in _events(ev, "RewardTo")
            if len(t) > 2 and _wallet_is(t[1], wallet) and not _wallet_is(t[2], wallet)}


# ---------------------------------------------------------------------------
# 取引をまたぐ計算
# ---------------------------------------------------------------------------

def _events(ev, *names):
    return [e for e in (ev or {}).get("l", ()) if e[0] in names]


def _wallet_is(topic: int, wallet: str) -> bool:
    return _addr(topic) == wallet.lower()


def _in_order(txs: list) -> list:
    """古い順。同じブロックの中は、取得した並び (新しい順) を逆にして保つ。"""
    return sorted(reversed(txs), key=lambda t: int(t.get("block_number") or t.get("block") or 0))


def _v3_flows(txs: list, events: dict) -> dict:
    """
    V3 型 LP の取引ごとに、ポジション別の 追加 (lend) / 元本の戻り (recover) / 手数料 (fee) を最小単位で返す。
    元本と手数料の区別は関数名ではなくイベントで行う: DecreaseLiquidity の量が元本、Collect がそれを超えた分が手数料。
    解除と受け取りが別の取引になることがあるので、まだ受け取っていない元本を持ち越す。
    """
    liquidity, owed, tokens, out, strange = {}, {}, {}, {}, set()
    ordered = [t for t in _in_order(txs) if _events(events.get((t.get("hash") or "").lower()),
                                                    "V3Inc", "V3IncA", "V3Dec", "V3Col")]

    def find(ev, key, a0, a1):
        """量が一致する転送から token0 / token1 を割り出す (アドレスの小さい方が token0)。"""
        known = tokens.get(key)
        if known and all(known):
            return known
        c = [{t[0] for t in ev.get("t", ()) if t[3] == a} if a else set() for a in (a0, a1)]
        pair = list(known or (None, None))
        for i in (0, 1):
            only = c[i] - ({pair[1 - i]} if pair[1 - i] else set())
            if len(only) == 1 and not pair[i]:
                pair[i] = next(iter(only))
        if all(pair) and pair[0] > pair[1]:
            pair = [None, None]
        tokens[key] = tuple(pair)
        return tokens[key]

    # 1周目: トークンの組を割り出す (片側だけの取引もあるので、全部の取引を見てから使う)
    for t in ordered:
        ev = events[(t["hash"]).lower()]
        for name, npm, topics, w in _events(ev, "V3Inc", "V3IncA", "V3Col"):
            amts = w[1:3] if name in ("V3Inc", "V3Col") else w[2:4]
            find(ev, (npm, topics[0]), *amts)
    for t in ordered:
        h = t["hash"].lower()
        ev = events[h]
        res: dict = {}
        ok = True
        for name, npm, topics, w in _events(ev, "V3Inc", "V3IncA", "V3Dec", "V3Col"):
            key = (npm, topics[0])
            p = res.setdefault(key, {"lend": defaultdict(int), "recover": defaultdict(int), "fee": defaultdict(int),
                                     "dec": False})
            pair = tokens.get(key) or (None, None)
            if name in ("V3Inc", "V3IncA"):
                liq, amts = (w[0], w[1:3]) if name == "V3Inc" else (w[1], w[2:4])
                liquidity[key] = liquidity.get(key, 0) + liq
                kinds = [("lend", amts[0], amts[1])]
            elif name == "V3Dec":
                liquidity[key] = liquidity.get(key, 0) - w[0]
                if liquidity[key] < 0:  # 自分で入れた分より多い = 別の場所で作った・増やしたポジション
                    strange.add(key)
                o = owed.setdefault(key, [0, 0])
                o[0] += w[1]
                o[1] += w[2]
                p["dec"] = True
                continue
            else:
                o = owed.setdefault(key, [0, 0])
                back = [min(o[i], w[1 + i]) for i in (0, 1)]
                for i in (0, 1):
                    o[i] -= back[i]
                kinds = [("recover", *back), ("fee", w[1] - back[0], w[2] - back[1])]
                if any(back):
                    p["got"] = True
            for kind, a0, a1 in kinds:
                for tok, a in zip(pair, (a0, a1)):
                    if a and not tok:
                        ok = False
                    elif a:
                        p[kind][tok] += a
        out[h] = {"ok": ok, "pos": [
            {"id": k[1], "npm": k[0], "strange": k in strange, "lend": dict(p["lend"]), "recover": dict(p["recover"]), "fee": dict(p["fee"]),
             # 全部解除して、元本も全部受け取った取引 = 差損を確定させる
             "closed": liquidity.get(k, 0) == 0 and not any(owed.get(k, (0, 0))) and bool(p["dec"] or p.get("got"))}
            for k, p in res.items()]}
    return out


def prepare(txs: list, events: dict, wallet: str, transfers: list = ()) -> dict:
    """分類の前に、取引をまたいで分かることをまとめておく。"""
    fire = defaultdict(int)   # Firelight: 期間番号 → 申請した stXRP
    opens = defaultdict(list) # Flamix: ポジション番号 → [(ブロック, トークン, 預けた証拠金)] (旧版は同じ番号を使い回す)
    paid = defaultdict(int)   # Flamix: 決済の取引で実際に届いたチップ
    block = {}
    for t in transfers:
        h = (t.get("transaction_hash") or t.get("tx_hash") or "").lower()
        block[h] = t.get("block_number") or 0
        frm, to = (((t.get(k) or {}).get("hash") or "").lower() for k in ("from", "to"))
        if (to == wallet.lower() and (frm in FLAMIX_FLOORS or frm in FLAMIX_POOLS)
                and ((t.get("token") or {}).get("address_hash") or "").lower() in FLAMIX_CHIPS):
            paid[h] += int((t.get("total") or {}).get("value") or 0)
    for h, ev in events.items():
        for _, a, topics, w in _events(ev, "FlReq"):
            if a == FIRELIGHT and _wallet_is(topics[1], wallet):
                fire[w[0]] += w[2]
        for _, a, topics, _w in _events(ev, "FlxOpen"):
            sent = [t for t in ev.get("t", ()) if t[1] == wallet.lower() and t[2] in FLAMIX_FLOORS and t[0] in FLAMIX_CHIPS]
            if len(sent) == 1:
                opens[topics[0]].append((block.get(h, 0), FLAMIX_CHIPS[sent[0][0]], sent[0][3]))
    return {"v3": _v3_flows(txs, events), "fire": fire, "opens": opens, "paid": paid}


# ---------------------------------------------------------------------------
# 行を作る道具
# ---------------------------------------------------------------------------

def _vol(r) -> Decimal:
    return Decimal(r.get("volume") or "0")


def _tok(r) -> str:
    return (r.get("_tok") or ("", ""))[1]


def _key(r) -> str:
    """同じ資産かどうかの鍵。FLR と WFLR は同じとみなす。"""
    return "flr" if (r["base"] == "FLR" and not _tok(r)) or _tok(r) == WFLR_ADDRESS else _tok(r)


def _live(group_rows) -> list:
    return [r for r in group_rows if _vol(r) > 0 and not r.get("_locked") and not r.get("_delete")]


def _incoming(r) -> bool:
    return r.get("_dir") == "in"


def _new(group_rows, **kw) -> dict:
    t = group_rows[0]
    row = {k: t.get(k) for k in ("timestamp", "source", "tx_hash", "block")}
    row.update(price="", counter="JPY", counter_volume="", fee="0", fee_ccy="FLR", status="skip", comment="")
    row.update(kw)
    return row


def _skip(r, comment) -> None:
    r["action"] = "RECOVER" if _incoming(r) else "SENDFEE"
    r["status"] = "skip"
    r["comment"] = comment


def _ledger(r, proto, pool, comment, **kw) -> None:
    """元本の出入りとして台帳 (差分計上) に載せる。"""
    r["action"] = "RECOVER" if _incoming(r) else "LEND"
    r["status"] = "skip"
    r["comment"] = comment
    r["_lp"] = (proto, "recover" if _incoming(r) else "lend")
    r["_pool"] = pool
    r.update(kw)


def _settle(group_rows, ctx, items, label, swap=False) -> None:
    """
    取引の出入りを、イベントから分かった内訳 (items) に置き換える。
    items: {"tok": (シンボル, アドレス), "vol": Decimal, "dir": "in"|"out", 行に入れる項目…}
    内訳で説明できない残りは、swap=True で「1種類減って1種類増えた」なら Swap、それ以外は要確認にする。
    """
    net, meta = defaultdict(Decimal), {}
    fee = Decimal(0)
    for r in _live(group_rows):
        k = _key(r)
        net[k] += _vol(r) if _incoming(r) else -_vol(r)
        if k not in meta or r["base"] == "FLR":
            meta[k] = (r["base"], r.get("_tok"))
        fee += Decimal(r.get("fee") or "0")
        r["_delete"] = True
    if ctx["native"]:
        net["flr"] += ctx["native"]
        meta["flr"] = ("FLR", None)
        ctx["native_done"].add(ctx["hash"])
    out, gross = [], defaultdict(Decimal)
    for it in items:
        it = dict(it)
        (sym, addr), vol, d = it.pop("tok"), it.pop("vol"), it.pop("dir")
        k = "flr" if sym == "FLR" or addr == WFLR_ADDRESS else addr
        net[k] -= vol if d == "in" else -vol
        gross[k] += vol
        base, tok = meta.get(k, (sym, (sym, addr) if addr else None))
        out.append(_new(group_rows, base=base, _tok=tok, _dir=d, volume=format_decimal(vol), **it))
        meta.setdefault(k, (base, tok))
    rest = {k: v for k, v in net.items() if abs(v) > Decimal("1e-9") + gross[k] * Decimal("1e-9")}
    neg, pos = [k for k in rest if rest[k] < 0], [k for k in rest if rest[k] > 0]
    if swap and len(neg) == 1 and len(pos) == 1:
        s, g = -rest[neg[0]], rest[pos[0]]
        out.append(_new(group_rows, action="SELL", status="export", base=meta[neg[0]][0], _tok=meta[neg[0]][1], _dir="out",
                        volume=format_decimal(s), counter=meta[pos[0]][0], _ctok=meta[pos[0]][1],
                        counter_volume=format_decimal(g), price=ratio_str(g, s),
                        comment=f"[{label}] Swap {meta[neg[0]][0]} to {meta[pos[0]][0]}"))
    else:
        for k, v in rest.items():
            out.append(_new(group_rows, action="BUY" if v > 0 else "SELL", status="review", base=meta[k][0], _tok=meta[k][1],
                            _dir="in" if v > 0 else "out", volume=format_decimal(abs(v)),
                            comment=f"[{label}] {meta[k][0]}（1つの取引で複数の操作があり、内訳を分けきれなかった分）"))
    if out and fee:
        first = next((r for r in out if r["status"] == "export"), out[0])
        first["fee"] = format_decimal(fee)
    ctx["new_rows"].extend(out)


def _review(group_rows, comment_fmt) -> None:
    for r in _live(group_rows):
        r["action"] = "BUY" if _incoming(r) else "SELL"
        r["status"] = "review"
        r["comment"] = comment_fmt.format(r["base"])


def _units(ctx, addr, raw):
    """最小単位 → ((シンボル, アドレス), 数量)。小数の桁が分からないトークンは None。"""
    if addr in (ZERO_ADDRESS, "flr"):
        return ("FLR", ""), Decimal(format_units(raw, 18))
    info = ctx["tokens"].get(addr)
    return ((info[0], addr), Decimal(format_units(raw, info[1]))) if info else None


# よく使うトークンの (シンボル, 小数の桁)。自分のトークン転送に出てこなくても分かるように
BASE_TOKENS = {
    WFLR_ADDRESS: ("WFLR", 18), _FXRP[1]: ("FXRP", 6), _USDT0[1]: ("USD₮0", 6), _SFLR[1]: ("sFLR", 18),
    FIRELIGHT: ("stXRP", 6), BANK: ("BANK", 18),
    "0x0988c6ba244a90c07a917ebe609eb3264be716ff": ("stFLR", 18),
    "0xfbda5f676cb37624f28265a144a48b0d6e87d3b6": ("USDC.e", 6),
    "0x1502fa4be69d526124d453619276faccab275d3d": ("WETH", 18),
    "0x26a1fab310bd080542dc864647d05985360b16a5": ("flrETH", 18),
    "0x6cd3a5ba46fa254d4d2e3c2b37350ae337e94a0f": ("CDP", 18),
}


def token_table(transfers: list) -> dict:
    """アドレス → (シンボル, 小数の桁)。"""
    out = dict(BASE_TOKENS)
    for t in transfers:
        i = t.get("token") or {}
        a = (i.get("address_hash") or i.get("address") or "").lower()
        if a and i.get("symbol") and str(i.get("decimals") or "").isdigit():
            out.setdefault(a, (i["symbol"], int(i["decimals"])))
    return out


def alias_wrapped(rows: list) -> None:
    """ラップドトークン・Flamix のチップを、中身のトークンに読み替える (分類の前に一度だけ)。"""
    for r in rows:
        a = _tok(r)
        real = WRAPPED.get(a) or FLAMIX_CHIPS.get(a)
        if real:
            r["_wrapped"] = r["base"]
            r["base"], r["_tok"] = real[0], real
            r["_chip"] = a in FLAMIX_CHIPS


# ---------------------------------------------------------------------------
# V3 型 LP
# ---------------------------------------------------------------------------

def _npm_dex(ctx) -> str:
    return NPMS.get(ctx["to_addr"]) or "V3 LP"


def match_v3(g, sends, receives, ctx):
    return ctx["own"] and is_npm(ctx["tx_info"].get("to"))


def handle_v3(g, sends, receives, ctx):
    dex = _npm_dex(ctx)
    if "safeTransferFrom" in ctx["method"]:
        # ポジション (NFT) を自動複利などのコントラクトに渡した。戻るのは使い切れなかった端数だけ
        for r in _live(g):
            _skip(r, f"[{dex}] LP の NFT を渡した時の端数の戻り {r['base']}")
        return
    flows = ctx["prep"]["v3"].get(ctx["hash"])
    if not flows:
        if _live(g) or ctx["native"]:
            _review(g, f"[{dex}] LP の操作 {{}}（取引の記録を取得できなかったため、元本と手数料を分けられません）")
        return
    items, ok = [], flows["ok"]
    for p in flows["pos"]:
        tag = {"_pool": f"{dex} #{p['id']} ({p['npm'][:6]})", "_v3_closed": p["closed"]}
        for kind in ("lend", "recover", "fee"):
            names = []
            for tok, raw in p[kind].items():
                u = _units(ctx, tok, raw)
                if not u:
                    ok = False
                    continue
                names.append(u[0][0])
                items.append({"tok": u[0], "vol": u[1], "dir": "out" if kind == "lend" else "in", "_kind": kind, **tag})
            pair = "-".join(names)
            for it in items:
                if it.get("_kind") != kind:
                    continue
                it.pop("_kind")
                if kind == "lend":
                    it.update(action="LEND", comment=f"[{dex}] Add LP {pair}", _lp=(dex, "lend"))
                elif kind == "recover" and p["strange"]:
                    it.update(action="BUY", status="review",
                              comment=f"[{dex}] Remove LP {pair}（自分で入れた記録より多い元本。NFT を受け取った・他のコントラクトが増やした分かもしれません）")
                    it.pop("_pool")
                    it.pop("_v3_closed")
                elif kind == "recover":
                    it.update(action="RECOVER", comment=f"[{dex}] Remove LP {pair}", _lp=(dex, "recover"))
                else:
                    it.update(action="BONUS", status="export", comment=f"[{dex}] Claim LP Rewards")
                    it.pop("_pool")
                    it.pop("_v3_closed")
    if not ok:
        _review(g, f"[{dex}] LP の操作 {{}}（どのトークンが動いたか特定できませんでした）")
        return
    if items or _live(g):
        _settle(g, ctx, items, dex)


# ---------------------------------------------------------------------------
# Firelight (stXRP): 申請から受け取りまで期間があり、その間に補償の支払いで減ることがある → 受け取り時に Swap
# ---------------------------------------------------------------------------

def match_firelight(g, sends, receives, ctx):
    return ctx["own"] and ctx["to_addr"] == FIRELIGHT and any(
        k in ctx["method"] for k in ("redeem", "withdraw", "claimWithdraw"))


def handle_firelight(g, sends, receives, ctx):
    tag = "[stXRP Staking]"
    if _events(ctx["ev"], "FlReq"):
        for r in _live(g):
            _skip(r, f"{tag} Request Unstake stXRP（受け取り時に Swap として計上）")
        return
    claims = [e for e in _events(ctx["ev"], "FlClaim") if _wallet_is(e[2][0], ctx["wallet"])]
    shares = sum(ctx["prep"]["fire"].get(e[3][1], 0) for e in claims)
    got = [r for r in _live(g) if _incoming(r) and r["base"] == "FXRP"]
    if len(got) == 1 and claims and all(ctx["prep"]["fire"].get(e[3][1]) for e in claims):
        r, s = got[0], Decimal(format_units(shares, 6))
        r.update(action="SELL", status="export", base="stXRP", _tok=("stXRP", FIRELIGHT), counter="FXRP", _ctok=r["_tok"],
                 counter_volume=r["volume"], price=ratio_str(_vol(r), s), volume=format_decimal(s), _dir="out",
                 comment=f"{tag} Unstake stXRP（待機後の受け取り）")
        return
    _review(g, f"{tag} {{}}（申請した stXRP の量と対応づけられませんでした）")


# ---------------------------------------------------------------------------
# Morpho の Bundler (レバレッジの組み立て・解消など、1つの取引に複数の操作が入る)
# ---------------------------------------------------------------------------

_MORPHO = {
    # イベント: (ウォレットのトピック位置, 量の位置, 向き, 区分, 台帳の役割, 状態, 説明)
    "MSupply": (2, 0, "out", "LEND", "lend", "skip", "Supply"),
    "MSupplyCol": (2, 0, "out", "LEND", "lend", "skip", "Supply"),
    "MWithdraw": (1, 1, "in", "RECOVER", "recover", "skip", "Withdraw"),
    "MWithdrawCol": (1, 1, "in", "RECOVER", "recover", "skip", "Withdraw"),
    "MBorrow": (1, 1, "in", "BORROW", "borrow", "export", "Borrow"),
    "MRepay": (2, 0, "out", "RETURN", "return", "export", "Repay"),
}


def match_bundler(g, sends, receives, ctx):
    return ctx["own"] and ctx["to_addr"] == MORPHO_BUNDLER


def handle_bundler(g, sends, receives, ctx):
    items = []
    for name, _, topics, w in _events(ctx["ev"], *_MORPHO):
        who, at, d, action, role, status, verb = _MORPHO[name]
        if not _wallet_is(topics[who], ctx["wallet"]):
            continue
        toks = {t[0] for t in ctx["ev"].get("t", ()) if t[3] == w[at]}
        u = _units(ctx, next(iter(toks)), w[at]) if len(toks) == 1 else None
        if not u:
            items = []
            break
        sym = "FLR" if u[0][0] == "WFLR" else u[0][0]
        items.append({"tok": u[0], "vol": u[1], "dir": d, "action": action, "status": status, "_lp": ("Morpho", role),
                      "_pool": f"Morpho:{sym}", "comment": f"[Morpho] {verb} {u[0][0]}"})
    if not items:
        _review(g, "[Morpho] {}（まとめて実行された取引。内訳を分けきれませんでした）")
        return
    _settle(g, ctx, items, "Morpho", swap=bool(_events(ctx["ev"], "Swap")))


# ---------------------------------------------------------------------------
# SparkDEX Perps: 証拠金の出入りは記録せず、決済で確定した損益だけを margin_rows で出す
# ---------------------------------------------------------------------------

PERPS_LP = "SparkDEX Perps LP"


def match_perps(g, sends, receives, ctx):
    if ctx["own"]:
        return ctx["to_addr"] in PERPS_TRADE | PERPS_STORES and not is_reward_method(ctx["method"])
    return any(r.get("counterparty") in PERPS_STORES for r in _live(g))


def _lp_ledger(r):
    sym = "FLR" if r["base"] == "WFLR" else r["base"]
    _ledger(r, PERPS_LP, f"{PERPS_LP}:{sym}", f"[SparkDEX Perps] {'Withdraw' if _incoming(r) else 'Deposit'} LP {r['base']}",
            _async=True)


def handle_perps(g, sends, receives, ctx):
    lp = bool(_events(ctx["ev"], "LpOut")) or any(e[1] in PERPS_STORES for e in _events(ctx["ev"], "PerpCancel"))
    if ctx["own"] and ctx["to_addr"] in PERPS_STORES:
        orders = _events(ctx["ev"], "LpOrder")
        if not orders and "cancel" not in ctx["method"].lower():
            _review(g, "[SparkDEX Perps] LP の操作 {}（取引の記録を取得できませんでした）")
            return
        items = []
        for _, _a, topics, w in orders:
            asset = _addr(topics[2])
            if w[0] == 0:  # 0 = 預け入れの申請
                u = _units(ctx, asset, w[1])
                if u:
                    sym = "FLR" if u[0][0] == "WFLR" else u[0][0]
                    items.append({"tok": u[0], "vol": u[1], "dir": "out", "action": "LEND", "_lp": (PERPS_LP, "lend"),
                                  "_pool": f"{PERPS_LP}:{sym}", "_async": True,
                                  "comment": f"[SparkDEX Perps] Deposit LP {u[0][0]}"})
            if w[3]:
                items.append({"tok": ("FLR", ""), "vol": Decimal(format_units(w[3], 18)), "dir": "out", "action": "DEFIFEE",
                              "status": "export", "comment": "[SparkDEX Perps] LP の申請の実行手数料"})
        if orders:
            _settle(g, ctx, items, "SparkDEX Perps")
        else:
            for r in _live(g):
                _lp_ledger(r)
        return
    for r in _live(g):
        if ctx["own"] or r.get("counterparty") in PERPS_STORES:
            if lp and not ctx["own"]:
                _lp_ledger(r)
            else:
                _skip(r, "[SparkDEX Perps] " + (f"証拠金・払い出し {r['base']}（損益は決済の行で計上）" if _incoming(r)
                                                else f"証拠金・実行手数料の預け入れ {r['base']}（損益は決済の行で計上）"))
    ctx["native_done"].add(ctx["hash"])


# ---------------------------------------------------------------------------
# Flamix
# ---------------------------------------------------------------------------

def match_flamix(g, sends, receives, ctx):
    return any(r.get("_chip") or _tok(r) in FLAMIX_POOLS for r in _live(g))


def handle_flamix(g, sends, receives, ctx):
    rows = _live(g)
    # 入金 (資産 → チップ)・出金 (チップ → 資産): 中身が同じなので、差し引きゼロならスキップ
    net = defaultdict(Decimal)
    for r in rows:
        net[_key(r)] += _vol(r) if _incoming(r) else -_vol(r)
    net["flr"] += ctx["native"]
    minted = any(r.get("_chip") and r.get("counterparty") == ZERO_ADDRESS for r in rows)
    if minted and all(abs(v) <= Decimal("0.00001") for v in net.values()):
        for r in rows:
            _skip(r, f"[Flamix] {'チップ' if r.get('_chip') else r['base']}の入出金（チップは預けた資産と同じもの）")
        ctx["native_done"].add(ctx["hash"])
        return
    closing = bool(_events(ctx["ev"], "FlxClose"))
    for r in rows:
        pool = _tok(r) if _tok(r) in FLAMIX_POOLS else None
        cp = r.get("counterparty")
        if pool:  # プールのシェア (lx…)
            name = f"Flamix LP:{FLAMIX_POOLS[pool].replace('WFLR', 'FLR')}"
            r.update(action="SENDFEE", status="skip", _lp=("Flamix LP", "lp_in" if _incoming(r) else "lp_out"), _pool=name,
                     _async=True, comment=f"[Flamix] {'Receive' if _incoming(r) else 'Return'} Pool Share {r['base']}")
        elif r.get("_chip") and cp == ZERO_ADDRESS:
            _skip(r, f"[Flamix] チップの入出金 {r['base']}")
        elif r.get("_chip") and (cp in FLAMIX_FLOORS or (cp in FLAMIX_POOLS and closing)):
            _skip(r, f"[Flamix] 証拠金{'・払い出し' if _incoming(r) else ''} {r['base']}（損益は決済の行で計上）")
        elif r.get("_chip") and cp in FLAMIX_POOLS:
            sym = r["base"].replace("WFLR", "FLR")
            _ledger(r, "Flamix LP", f"Flamix LP:{sym}", f"[Flamix] {'Withdraw' if _incoming(r) else 'Deposit'} LP {r['base']}",
                    _async=True)
        elif r["base"] == "FLR" and _vol(r) < Decimal("1e-9"):
            _skip(r, "[Flamix] 注文に付ける最小単位の FLR")
        elif r["status"] == "review":
            r["comment"] = f"[Flamix] {r['base']}（どの操作か判定できませんでした）"


# ---------------------------------------------------------------------------
# FlareBank (BANK / wBANK)
# ---------------------------------------------------------------------------

_BANK_POOL = "FlareBank:FLR"


def match_flarebank(g, sends, receives, ctx):
    return (ctx["own"] and ctx["to_addr"] in (BANK, WBANK)) or any(
        r.get("counterparty") == BANK and r["base"] == "WFLR" for r in _live(g))


def handle_flarebank(g, sends, receives, ctx):
    tag = "[FlareBank]"
    mine = [e for e in _events(ctx["ev"], "BankBuy", "BankSell", "BankWrap", "BankUnwrap") if _wallet_is(e[2][0], ctx["wallet"])]
    for r in _live(g):
        if r["base"] == "WFLR" and _incoming(r) and r.get("counterparty") == BANK:
            # 配当。売却代金もここから一緒に払われるので、売却で計上済みの分は台帳から差し引く
            _ledger(r, "FlareBank", _BANK_POOL, f"{tag} 売却代金の受け取り（売却時に計上済み）", _excess_comment=f"{tag} 配当 WFLR")
        elif r.get("_wrapped") == "wBANK" and r.get("counterparty") == ZERO_ADDRESS or (
                r["base"] == "BANK" and r.get("counterparty") == WBANK):
            _skip(r, f"{tag} BANK ⇔ wBANK の包み直し")
    for name, _, _t, w in mine:
        a, b = (Decimal(format_units(x, 18)) for x in w[:2])
        if name == "BankBuy":
            pay = [r for r in _live(g) if r["base"] == "FLR" and not _incoming(r)]
            if len(pay) == 1 and b > 0:
                pay[0].update(status="export", action="SELL", counter="BANK", _ctok=("BANK", BANK), counter_volume=format_decimal(b),
                              price=ratio_str(b, _vol(pay[0])), comment=f"{tag} Swap FLR to BANK")
        elif name == "BankSell" and a > 0:
            ctx["new_rows"].append(_new(
                g, action="SELL", status="export", base="BANK", _tok=("BANK", BANK), volume=format_decimal(a), counter="WFLR",
                _ctok=_WFLR, counter_volume=format_decimal(b), price=ratio_str(b, a),
                comment=f"{tag} Swap BANK to WFLR（代金は後の withdraw で届く）"))
            ctx["new_rows"].append(_new(
                g, action="LEND", base="WFLR", _tok=_WFLR, _dir="out", volume=format_decimal(b), _lp=("FlareBank", "lend"),
                _pool=_BANK_POOL, comment=f"{tag} 売却代金（未受け取り）"))
        elif name in ("BankWrap", "BankUnwrap") and a > b:
            ctx["new_rows"].append(_new(
                g, action="LOSS", status="export", base="BANK", _tok=("BANK", BANK), volume=format_decimal(a - b),
                comment=f"{tag} 包み直しの手数料 BANK（1%）"))
    for r in _live(g):
        if r["status"] == "review" and r["base"] == "BANK" and ctx["method"].startswith("transfer"):
            r["comment"] = "[Transfer] Send BANK" if not _incoming(r) else "[Transfer] Receive BANK"


# ---------------------------------------------------------------------------
# 解除の受け取り (xSPRK / KII)
# ---------------------------------------------------------------------------

def match_finalize(g, sends, receives, ctx):
    return ctx["own"] and ctx["to_addr"] in FINALIZE and "finalizeRedeem" in ctx["method"]


def handle_finalize(g, sends, receives, ctx):
    tag, sym, es = FINALIZE[ctx["to_addr"]]
    done = [e[3] for e in _events(ctx["ev"], "Finalize")]
    if len(done) != 1:
        _review(g, f"{tag} {{}}（{es} の解除の受け取り。預けた分の戻りなら出力不要）")
        return
    es_amt, amt = (Decimal(format_units(x, 18)) for x in done[0][:2])
    tok = None
    for r in _live(g):
        if r["base"] == sym:
            tok = r.get("_tok")
            _skip(r, f"{tag} {es} → {sym} の解除（元本の戻り）")
    if es_amt - amt > Decimal("0.000001"):
        ctx["new_rows"].append(_new(g, action="LOSS", status="export", base=sym, _tok=tok, volume=format_decimal(es_amt - amt),
                                    comment=f"{tag} 早期解除で減った分 {sym}"))


# ---------------------------------------------------------------------------
# 預かり証 (シェアトークン) を発行する Vault
# ---------------------------------------------------------------------------

def is_reward_method(method: str) -> bool:
    """報酬の受け取りと言い切れる関数名か (元本や担保の受け取りも claim… という名前になるので除く)。"""
    m = method.split("(")[0]
    low = m.lower()
    if any(low.startswith(x) for x in ("claimcollateral", "claimwithdraw", "claimredeem", "claimdeposit", "claimunst",
                                       "claimunlock", "claimrefund", "claimasset", "claimunderlying", "claimsurplus",
                                       "claimrequest", "claimprincipal", "claimcooldown")):
        return False
    return m in REWARD_METHODS or any(x in low for x in ("claim", "harvest", "getreward", "withdrawfee"))


REWARD_METHODS = {
    "setBatchManagerAnnualInterestRate",  # Enosys Loans: 金利の管理者が受け取る手数料
    "executeDirectMintingWithData",       # FAssets: ミントの実行を代行した手数料
    "0x34b4ddc7",                         # Spectra PT: YT の利回りを IBT で受け取る (claimYieldInIBT)
}


def _share_of(r):
    a = _tok(r)
    if a in SHARE_VAULTS:
        return a, SHARE_VAULTS[a]
    if r["base"].startswith(("STEERAV", "STEERUV")):
        return a, ("Steer", r["base"], False, ())
    return None


def match_shares(g, sends, receives, ctx):
    rows = _live(g)
    if any(_share_of(r) for r in rows):
        return True
    return (ctx["own"] and ctx["to_addr"] in SHARE_VAULTS and bool(rows or ctx["native"])
            and not is_reward_method(ctx["method"]))


def handle_shares(g, sends, receives, ctx):
    rows = _live(g)
    shares = {s[0]: s[1] for s in map(_share_of, rows) if s}
    method = ctx["method"].split("(")[0]
    moved = [r for r in rows if _share_of(r)]
    # シェアそのものを誰かと送り合った場合は、預け入れ・引き出しではない
    if method in ("transfer", "transferFrom") or (
            not ctx["own"] and moved and any(r.get("counterparty") not in (ZERO_ADDRESS, _tok(r)) for r in moved)) or len(shares) > 1:
        for r in rows:
            r["comment"] = f"[Transfer] {'Receive' if _incoming(r) else 'Send'} {r['base']}（預かり証のトークン）" \
                if _share_of(r) else r["comment"]
        return
    vault, (proto, name, later, _) = next(iter(shares.items())) if shares else (ctx["to_addr"], SHARE_VAULTS[ctx["to_addr"]])
    pool = f"{proto}:{name}"
    if proto == "Teralend" and method.startswith(("borrow", "repay")):
        return _teralend_debt(g, ctx, name)
    if not moved and not later:
        _review(g, f"[{proto}] {{}}（預かり証が動いていない取引。預け入れ・引き出しと判定できません）")
        return
    extra = {"_async": True} if later else {}
    for r in rows:
        if _share_of(r):
            r.update(action="SENDFEE", status="skip", _lp=(proto, "lp_in" if _incoming(r) else "lp_out"), _pool=pool, **extra,
                     comment=f"[{proto}] {'Receive' if _incoming(r) else 'Return'} Vault Share {r['base']}")
        else:
            _ledger(r, proto, pool, f"[{proto}] {'Withdraw' if _incoming(r) else 'Deposit'} {r['base']}", **extra)
    if ctx["native"] > 0 and any(r["_lp"][1] == "lp_out" for r in rows):
        ctx["new_rows"].append(_new(g, action="RECOVER", base="FLR", volume=format_decimal(ctx["native"]), _dir="in",
                                    _lp=(proto, "recover"), _pool=pool, comment=f"[{proto}] Withdraw FLR", **extra))
        ctx["native_done"].add(ctx["hash"])


def _teralend_debt(g, ctx, name):
    rows = _live(g)
    if ctx["native"]:
        flr = _new(g, action="BUY", status="review", base="FLR", volume=format_decimal(ctx["native"]), _dir="in")
        ctx["native_done"].add(ctx["hash"])
        ctx["new_rows"].append(flr)
        rows = rows + [flr]
    for r in rows:
        sym = "FLR" if r["base"] == "WFLR" else r["base"]
        inc = _incoming(r)
        r.update(action="BORROW" if inc else "RETURN", status="export", _lp=("Teralend", "borrow" if inc else "return"),
                 _pool=f"Teralend 借入:{sym}", comment=f"[Teralend] {'Borrow' if inc else 'Repay'} {r['base']}")


# ---------------------------------------------------------------------------
# Lodestar の借入 (LoanBook)
# ---------------------------------------------------------------------------

def match_lodestar(g, sends, receives, ctx):
    return ctx["own"] and ctx["to_addr"] == LODESTAR_BOOK and bool(_live(g))


def handle_lodestar(g, sends, receives, ctx):
    m = ctx["method"].split("(")[0]
    if m not in ("open", "addCollateral", "repay", "partialRepay", "rollover"):
        _review(g, f"[Lodestar] {m} {{}}")
        return
    for r in _live(g):
        inc = _incoming(r)
        if r["base"] != _USDT0[0]:
            _ledger(r, "Lodestar", f"Lodestar 担保:{r['base'].replace('WFLR', 'FLR')}",
                    f"[Lodestar] {'Withdraw' if inc else 'Deposit'} Collateral {r['base']}")
        elif m == "rollover" and not inc:
            r.update(action="LOSS", status="export", comment="[Lodestar] 借り換えの利息")
        else:
            r.update(action="BORROW" if inc else "RETURN", status="export", _lp=("Lodestar", "borrow" if inc else "return"),
                     _pool="Lodestar 借入:USD₮0", comment=f"[Lodestar] {'Borrow' if inc else 'Repay'} {r['base']}")


# ---------------------------------------------------------------------------
# 同じトークンを預けて戻す場所
# ---------------------------------------------------------------------------

def match_locker(g, sends, receives, ctx):
    m = ctx["method"].split("(")[0]
    return (ctx["own"] and ctx["to_addr"] in LOCKERS and not is_reward_method(m)
            and not m.startswith(("takeOrder", "clear")) and bool(_live(g)))


def handle_locker(g, sends, receives, ctx):
    name = LOCKERS[ctx["to_addr"]]
    for r in _live(g):
        _ledger(r, name, f"{name}:{r['base']}", f"[{name}] {'Withdraw' if _incoming(r) else 'Deposit'} {r['base']}",
                _excess="review", _excess_comment=f"[{name}] {r['base']} の受け取り（預けた分を超えています。報酬なら BONUS、交換なら相手を確認）")


# ---------------------------------------------------------------------------
# Derive (オプション・Perps。取引と決済は Flare の外)
# ---------------------------------------------------------------------------

def match_derive(g, sends, receives, ctx):
    return any(r.get("counterparty") == DERIVE_BRIDGE for r in _live(g))


def handle_derive(g, sends, receives, ctx):
    """
    証拠金の FXRP を出し入れする窓口。自分の口座への移動なので、預けた分までの戻りはスキップ。
    オプションや Perps の損益は Flare の外で USDC で決まるので、ここには出てこない。
    超えて戻った分は、Derive の中で買った分か利息か分からないので要確認。
    """
    for r in _live(g):
        if r["base"] == "FLR":
            if not _incoming(r):  # 送付に添えた FLR は LayerZero の手数料
                r.update(action="SENDFEE", status="export", comment="[Derive] Bridge Fee")
        elif r.get("counterparty") == DERIVE_BRIDGE:
            _ledger(r, "Derive", f"Derive:{r['base']}", f"[Derive] 証拠金の{'引き出し' if _incoming(r) else '預け入れ'} {r['base']}",
                    _async=True, _excess="review",
                    _excess_comment=f"[Derive] {r['base']} の受け取り（預けた分を超えています。Derive の取引履歴で理由を確認してください）")


# ---------------------------------------------------------------------------
# 返金・LP の直接解除
# ---------------------------------------------------------------------------

def match_refund(g, sends, receives, ctx):
    return ctx["own"] and ctx["to_addr"] == PREDICTION_MARKET and ctx["method"].startswith("refund")


def handle_refund(g, sends, receives, ctx):
    for r in _live(g):
        _skip(r, f"[PredictionMarket] 返金 {r['base']}")


def match_pair_burn(g, sends, receives, ctx):
    m = ctx["method"].split("(")[0]
    rows = _live(g)
    return (ctx["own"] and m == "burn" and ctx["to_name"] == "BlazeSwap" and len(rows) == 2
            and all(_incoming(r) and r.get("counterparty") == ctx["to_addr"] for r in rows))


def handle_pair_burn(g, sends, receives, ctx):
    pair = "-".join(r["base"] for r in _live(g))
    for r in _live(g):
        r.update(action="RECOVER", status="skip", _lp=("BlazeSwap", "recover"), comment=f"[BlazeSwap] Withdraw LP {pair}")


HANDLERS = [
    (match_refund, handle_refund),
    (match_perps, handle_perps),
    (match_flamix, handle_flamix),
    (match_flarebank, handle_flarebank),
    (match_firelight, handle_firelight),
    (match_v3, handle_v3),
    (match_bundler, handle_bundler),
    (match_finalize, handle_finalize),
    (match_lodestar, handle_lodestar),
    (match_shares, handle_shares),
    (match_derive, handle_derive),
    (match_locker, handle_locker),
    (match_pair_burn, handle_pair_burn),
]


# ---------------------------------------------------------------------------
# Perps の決済損益
# ---------------------------------------------------------------------------

def margin_rows(events: dict, prep: dict, tokens: dict, wallet: str, own: set = frozenset()) -> list:
    """
    決済・清算で確定した損益を MARGINGAIN / MARGINLOSS の行にする。
    SparkDEX: 損益 (資金調達料を引いた後) − 決済手数料。建てた時の手数料は建てた時、清算は証拠金の全額が損失。
              キーパーが実行した注文の実行手数料 (FLR) は経費 (自分の取引の中で実行されたときは返ってくる)。
              建てた時の手数料は、注文ごとの手数料 (FeePaid) から決済の分を引いて求める。
    Flamix:   払い出し − 預けた証拠金 (手数料・資金調達料・金利を引いた後の額)。
    """
    rows = []
    ctx = {"tokens": tokens}

    def add(ev, h, tok, amount, what, status="export"):
        dt = datetime.fromtimestamp(ev["ts"], tz=timezone.utc).astimezone(JST)
        if amount == 0:
            return
        rows.append({"timestamp": dt.strftime("%Y/%m/%d %H:%M:%S"), "source": "Flare_Wallet", "tx_hash": h, "block": ev.get("bn"),
                     "action": "MARGINGAIN" if amount > 0 else "MARGINLOSS", "base": tok[0], "_tok": tok if tok[1] else None,
                     "volume": format_decimal(abs(amount)), "price": "", "counter": "JPY", "counter_volume": "",
                     "fee": "0", "fee_ccy": "JPY", "comment": what, "status": status})

    for h, ev in events.items():
        if "ts" not in ev:
            continue
        for name, a, topics, w in _events(ev, "PerpDec", "PerpLiq", "PerpFee", "FlxClose"):
            who = 0 if name == "PerpLiq" else 1
            if not _wallet_is(topics[who], wallet):
                continue
            if name == "FlxClose":
                # その決済より前で、いちばん近い証拠金の預け入れ
                known = max((o for o in prep["opens"].get(topics[0], ()) if o[0] <= (ev.get("bn") or 0)), default=None, key=lambda o: o[0])
                tok, paid = known[1:] if known else (_WFLR, w[0])
                # 払い出しは実際に届いた量を使う (手数料の割り戻しが上乗せされることがある)
                one = len(_events(ev, "FlxClose")) == 1
                back = prep["paid"].get(h, 0) if one and prep["paid"].get(h, 0) > w[9] else w[9]
                add(ev, h, tok, Decimal(format_units(back, 18)) - Decimal(format_units(paid, 18)),
                    "[Flamix] 決済損益（手数料を引いた後）" if known else "[Flamix] 決済損益（預けた証拠金とトークンを確認してください）",
                    "export" if known else "review")
                continue
            if name == "PerpFee":
                if w[5] and h not in own:
                    add(ev, h, ("FLR", ""), -Decimal(format_units(w[5], 18)), "[SparkDEX Perps] 注文の実行手数料")
                    rows[-1].update(action="DEFIFEE", fee_ccy="FLR")
                # 清算 (w[6]) の手数料は、失った証拠金に含まれている
                closing = sum(e[3][9] for e in _events(ev, "PerpDec") if e[1] == a and e[2][0] == topics[0])
                opening = 0 if w[6] else w[1] - closing
                if opening <= 0:
                    continue
            asset = _addr(topics[1 if name == "PerpLiq" else 2])
            raw, what = {
                "PerpDec": lambda: (_signed(w[10]) - w[9], "決済損益（手数料・資金調達料を引いた後）"),
                "PerpFee": lambda: (-opening, "建てた時の手数料"),
                "PerpLiq": lambda: (-w[3], "清算（証拠金の全額）"),
            }[name]()
            u = _units(ctx, asset, abs(raw))
            if u:
                add(ev, h, u[0], u[1] if raw > 0 else -u[1], f"[SparkDEX Perps] {what}")
            else:
                add(ev, h, ("UNKNOWN", asset), Decimal(raw), f"[SparkDEX Perps] {what}（トークンの桁数が不明）", "review")
    return rows
