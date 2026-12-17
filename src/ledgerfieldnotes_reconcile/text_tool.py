"""reconcile_invoices: CSV text that is already in the conversation in, the full report out."""
import csv
import io
from pathlib import Path
import tempfile
from . import engine
from .wording import count, left_out

TEXT_MAX = 1_048_576  # CSV text passes through the conversation, so it stays small
TOOL = {
    "name":"reconcile_invoices",
    "description":("Match exact invoice IDs against payments and refunds in CSV text that is already in the conversation, "
                   "and return the full report. It does not read files. This never makes or schedules a payment."),
    "inputSchema":{
        "type":"object","properties":{
            "invoices_csv":{"type":"string","description":"UTF-8 CSV text with invoice_id,currency,amount"},
            "movements_csv":{"type":"string","description":"UTF-8 CSV text with movement_id,invoice_id,currency,amount"}
        },"required":["invoices_csv","movements_csv"],"additionalProperties":False
    },
    "annotations":{"readOnlyHint":True,"openWorldHint":False}
}

def answer(text,failed=False):
    return {"content":[{"type":"text","text":text}],"isError":failed}

def text_load(path,fields):
    """Engine load, with malformed-CSV errors naming the input they came from."""
    try:
        return engine.load(path,engine.Layout(fields))
    except csv.Error as e:
        raise ValueError(f"{path.name} is not valid CSV ({e}). Check its quote marks.") from None

def invoke(a):
    try:
        if not isinstance(a,dict) or set(a)!=set(TOOL["inputSchema"]["required"]):
            raise ValueError("Supply invoices_csv and movements_csv only.")
        items=[]
        for k in ("invoices_csv","movements_csv"):
            s=a[k]
            if not isinstance(s,str):
                raise ValueError(f"{k} must be CSV text.")
            if not s:
                raise ValueError(f"{k} is empty.")
            if "\x00" in s:
                raise ValueError(f"{k} contains a NUL character.")
            try:
                size=len(s.encode("utf-8"))
            except UnicodeEncodeError:
                raise ValueError(f"{k} contains a character that is not valid UTF-8 text.") from None
            if size>TEXT_MAX:
                raise ValueError(f"{k} is over 1 MiB. Use a smaller batch.")
            items.append(s)
        with tempfile.TemporaryDirectory(prefix="lf-reconcile-") as td:
            d=Path(td); inputs=[d/"invoices.csv",d/"movements.csv"]
            for path,value in zip(inputs,items):
                path.write_bytes(value.encode("utf-8"))
            invoices=text_load(inputs[0],engine.INVOICES)
            movements=text_load(inputs[1],engine.MOVEMENTS)
            f=io.StringIO(newline="")
            w=csv.writer(f)
            w.writerow(engine.FIELDS)
            w.writerows(engine.reconcile(invoices.items,movements.items,movements.repeated))
            output=f.getvalue()
        if len(output.encode("utf-8"))>TEXT_MAX:
            raise ValueError("Report exceeds 1 MiB. Use a smaller batch.")
        result=answer(output)
        note=left_out(invoices,movements)
        if movements.named_by_line:
            n=movements.named_by_line
            note=(note+" " if note else "")+f"{count(n,'payment row')} had no movement_id and {'is' if n==1 else 'are'} named by line number."
        if note:
            result["content"].append({"type":"text","text":note})
        return result
    except (ValueError,UnicodeError,csv.Error) as e:
        detail=" ".join(str(e).split())[:300] or "Check headers, currency, amounts and duplicate IDs."
        return answer(f"Invalid CSV input: {detail}",True)
    except OSError:
        return answer("The local reconciliation could not read its temporary files.",True)
