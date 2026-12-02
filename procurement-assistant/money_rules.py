"""Deterministic teaching-domain amount normalization, not model arithmetic."""
import re
from decimal import Decimal

NUMBER=r'(?:\d[\d,]*(?:\.\d+)?|[零〇一二两三四五六七八九十百千万点]+)'
MONEY=re.compile(r'('+NUMBER+r')\s*([万千百]?)\s*(元|分)')
DIGITS={'零':0,'〇':0,'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}


def number(value):
    if value[0].isdigit():
        return Decimal(value.replace(',',''))
    integer,_,fraction=value.partition('点')
    total=section=current=0
    for char in integer:
        if char in DIGITS:current=DIGITS[char]
        elif char=='万':total+=(section+current)*10000;section=current=0
        else:
            unit={'十':10,'百':100,'千':1000}[char]
            section+=(current or 1)*unit;current=0
    result=Decimal(total+section+current)
    if fraction:result+=Decimal('0.'+''.join(str(DIGITS[char]) for char in fraction))
    return result


def amount_cents(match):
    value=number(match.group(1))*{'':1,'百':100,'千':1000,'万':10000}[match.group(2)]
    cents=value*(100 if match.group(3)=='元' else 1)
    if cents!=cents.to_integral_value() or cents<=0:return None
    return int(cents)


def mentions(text):
    return [amount for match in MONEY.finditer(text) if (amount:=amount_cents(match)) is not None]


def budget_from_text(text):
    # Prefer explicitly labelled budgets; otherwise accept one unambiguous amount.
    if re.search(NUMBER+r'\s*元?\s*(?:或|到|至|~|—|-)\s*'+NUMBER+r'\s*元',text):return None
    labelled=re.findall(r'(?:总预算|预算上限|预算|金额上限)[^\d零〇一二两三四五六七八九十百千万点]{0,12}('+NUMBER+r'\s*[万千百]?\s*(?:元|分))',text)
    if not labelled and re.search(r'单价|报价|运费|价格',text):return None
    values=set(value for part in labelled for value in mentions(part)) if labelled else set(mentions(text))
    return next(iter(values)) if len(values)==1 else None
