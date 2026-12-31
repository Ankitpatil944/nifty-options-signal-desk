"""Both NSE bhavcopy formats normalise to the same table."""

import io
import zipfile

from tradingbot.data.bhavcopy import COLUMNS, parse, urls


def _zip(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


def test_udiff_format() -> None:
    text = (
        "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
        "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
        "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol\n"
        "2026-12-30,2026-12-30,FO,NSE,IDO,1,,NIFTY,,2027-01-05,2027-01-05,25150,CE,X,160,170,140,150.05,150,"
        "155,25149,150.05,100,5,999\n"
        "2026-12-30,2026-12-30,FO,NSE,IDF,2,,NIFTY,,2027-01-27,2027-01-27,,,X,25200,25300,25100,25210,25210,"
        "25200,25149,25210,10,1,50\n"
        "2026-12-30,2026-12-30,FO,NSE,STO,3,,ABCAPITAL,,2027-03-30,2027-03-30,360,PE,X,0,0,0,10,0,10,395,8,0,0,0\n"
    )
    df = parse(_zip("a.csv", text), ["NIFTY"])
    assert list(df.columns) == COLUMNS
    assert len(df) == 2
    opt = df[df["right"] == "CE"].iloc[0]
    assert opt["strike"] == 25150 and opt["close"] == 150.05 and opt["volume"] == 999
    assert (df["right"] == "FUT").sum() == 1


def test_legacy_format() -> None:
    text = (
        "INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,VAL_INLAKH,"
        "OPEN_INT,CHG_IN_OI,TIMESTAMP,\n"
        "OPTIDX,BANKNIFTY,31-Jan-2019,27000,PE,100,120,90,110,110,500,1,10,1,10-JAN-2019,\n"
        "FUTIDX,NIFTY,31-Jan-2019,0,XX,10873,10898,10830,10857.75,10857.75,95576,1,1,1,10-JAN-2019,\n"
    )
    df = parse(_zip("fo10JAN2019bhav.csv", text), ["NIFTY", "BANKNIFTY"])
    assert list(df.columns) == COLUMNS and len(df) == 2
    assert df.loc[df["symbol"] == "BANKNIFTY", "right"].iloc[0] == "PE"
    assert df.loc[df["symbol"] == "NIFTY", "right"].iloc[0] == "FUT"
    assert str(df["date"].iloc[0].date()) == "2019-01-10"


def test_url_picks_format_by_date() -> None:
    from datetime import date
    assert "BhavCopy_NSE_FO" in urls(date(2026, 12, 30))[0]
    assert urls(date(2019, 1, 10))[0].endswith("DERIVATIVES/2019/JAN/fo10JAN2019bhav.csv.zip")
