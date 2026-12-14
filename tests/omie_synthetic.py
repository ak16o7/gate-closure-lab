"""Synthetic OMIE files that reproduce every format quirk of SPEC 2 byte for byte.

latin-1 text, ';' separator, decimal comma (trades, precios_pibcic) or point (marginal files),
CRLF line endings, a trailing ';' on every row, a final ';'-only line, midnight timestamps
without a time part, A/B contract labels, unordered rows, blank sides and self-trades.
Agent and unit codes are invented.
"""

import datetime as dt
from dataclasses import dataclass

ES = "10YES-REE------0"
PT = "10YPT-REN------W"
TRADES_HEADER = (
    "Fecha;Contrato;Agente compra;Unidad compra;Zona compra;Agente venta;Unidad venta;"
    "Zona venta;Precio;Cantidad;Momento casación;"
)
PIBCIC_HEADER = (
    "Año;Mes;Día;Periodo;MáximoES;MáximoPT;MáximoMO;MínimoES;MínimoPT;MínimoMO;"
    "MedioES;MedioPT;MedioMO;"
)
HTML_404 = b"<!DOCTYPE html>\n<html><head><title>404</title></head><body>Not found</body></html>"

Side = tuple[str, str, str] | None


def comma(value: float, places: int = 2) -> str:
    return f"{value:.{places}f}".replace(".", ",")


@dataclass(frozen=True)
class Trade:
    contract: str
    buy: Side
    sell: Side
    price: float
    qty: float
    ts: str  # local 'dd/mm/yyyy HH:MM:SS', or 'dd/mm/yyyy' at midnight


def side_fields(side: Side) -> str:
    return ";;" if side is None else ";".join(side)


def trade_line(session: dt.date, trade: Trade) -> str:
    return (
        f"{session:%d/%m/%Y};{trade.contract};{side_fields(trade.buy)};{side_fields(trade.sell)};"
        f"{comma(trade.price)};{comma(trade.qty, 1)};{trade.ts};"
    )


def trades_file(session: dt.date, trades: list[Trade], *, crlf: bool = True) -> bytes:
    eol = "\r\n" if crlf else "\n"
    issued = session + dt.timedelta(days=1)
    lines = [
        f"OMIE - Mercado de electricidad;Fecha Emisión :{issued:%d/%m/%Y} - 02:28;;"
        f"{session:%d/%m/%Y};Transacciones realizadas en XBID;;;;",
        "",
        TRADES_HEADER,
        *(trade_line(session, t) for t in trades),
        ";" * 11,
        "",
    ]
    return eol.join(lines).encode("latin-1")


def marginal_file(kind: str, rows: list[tuple[dt.date, int, float, float]]) -> bytes:
    """rows: (delivery date, period, price PT, price ES) - PT comes first, as in OMIE files."""
    body = [f"{d:%Y;%m;%d};{p};{pt};{es};" for d, p, pt, es in rows]
    return "\r\n".join([f"{kind};", *body, "*", ""]).encode("latin-1")


def empty_marginal_file(kind: str) -> bytes:
    return f"{kind};\r\n*\r\n".encode("latin-1")


def pibcic_file(day: dt.date, rows: list[tuple[int, float, float, float]]) -> bytes:
    """rows: (period, max ES, min ES, avg ES). PT and MO are written as 0 (no trades)."""
    body = [
        f"{day.year};{day.month};{day.day};{p};{comma(mx)};0;0;{comma(mn)};0;0;{comma(avg)};0;0;"
        for p, mx, mn, avg in rows
    ]
    lines = [
        f"OMIE - Mercado de electricidad;Fecha Emisión :{day:%d/%m/%Y} - 02:28;;{day:%d/%m/%Y};"
        "Precios Máximos, Mínimos y Medios ponderados del Mercado Continuo;;;;",
        "",
        PIBCIC_HEADER,
        *body,
        ";" * 13,
        "",
    ]
    return "\r\n".join(lines).encode("latin-1")


def pibcic_tot_file(
    day: dt.date, rows: list[tuple[int, str, str, dict[int, float]]], *, periods: int = 96
) -> bytes:
    """rows: (round, 'Total Compras'|'Total Ventas', country, {period: MW}). Blanks elsewhere.

    Layout of OMIE's file model 5.3.2.6, including the stray space before the first period.
    """
    columns = [f"H{(p - 1) // 4 + 1}Q{(p - 1) % 4 + 1}" for p in range(1, periods + 1)]
    header = "Ronda;Total;Pais; " + ";".join(columns) + ";"
    body = [
        f"{rnd};{total};{country};"
        + ";".join(comma(values[p], 1) if p in values else "" for p in range(1, periods + 1))
        + ";"
        for rnd, total, country, values in rows
    ]
    lines = [
        f"OMIE - Mercado de electricidad;Fecha Emisión :{day:%d/%m/%Y} - 01:34;;{day:%d/%m/%Y};"
        "Total negociado tras el Mercado Continuo;;;;",
        header,
        *body,
        ";" * (periods + 3),
        "",
    ]
    return "\r\n".join(lines).encode("latin-1")
