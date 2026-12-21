import os
import sys
import json
import math

# Ensure workspace root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import create_app
from app.models.resource import Resource


def calculate_percentile(data, p):
    """Calculate the p-th percentile (0 <= p <= 100) using linear interpolation."""
    if not data:
        return None
    sorted_data = sorted(data)
    n = len(sorted_data)
    if n == 1:
        return float(sorted_data[0])

    k = (n - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_data[int(k)])
    d0 = sorted_data[int(f)] * (c - k)
    d1 = sorted_data[int(c)] * (k - f)
    return float(d0 + d1)


def _to_numeric(val):
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def _empty_bucket():
    return {
        'n': 0,
        'total_ms': [],
        'generation_ms': [],
        'theme_ms': [],
        'tokens': [],
    }


def _summarize_bucket(bucket):
    n = bucket['n']
    tot_list = bucket['total_ms']
    gen_list = bucket['generation_ms']
    thm_list = bucket['theme_ms']
    tok_list = bucket['tokens']

    return {
        'n': n,
        'small_sample': (n < 20),
        'total_ms_med': calculate_percentile(tot_list, 50) if tot_list else None,
        'total_ms_p95': calculate_percentile(tot_list, 95) if tot_list else None,
        'generation_ms_med': calculate_percentile(gen_list, 50) if gen_list else None,
        'generation_ms_p95': calculate_percentile(gen_list, 95) if gen_list else None,
        'theme_ms_med': calculate_percentile(thm_list, 50) if thm_list else None,
        'avg_tokens': (sum(tok_list) / len(tok_list)) if tok_list else None,
    }


def aggregate_telemetry_stats(rows):
    """
    Pure aggregation function accepting an iterable of (resource_type, telemetry_json_or_None).
    Returns dict keyed by resource_type with overall counts and separate grounded/ungrounded stats.
    Latency and token stats use ONLY rows with valid telemetry; malformed JSON rows are skipped.
    """
    grouped = {}
    for resource_type, raw_telemetry in rows:
        rtype = resource_type or 'unknown'
        if rtype not in grouped:
            grouped[rtype] = {
                'rows_total': 0,
                'n_with_telemetry': 0,
                'grounded_n': 0,
                'ungrounded_n': 0,
                'retrieval_failed_n': 0,
                'all': _empty_bucket(),
                'grounded': _empty_bucket(),
                'ungrounded': _empty_bucket(),
            }

        entry = grouped[rtype]
        entry['rows_total'] += 1

        if not raw_telemetry:
            continue

        try:
            if isinstance(raw_telemetry, dict):
                telem = raw_telemetry
            elif isinstance(raw_telemetry, str):
                telem = json.loads(raw_telemetry)
            else:
                continue
            if not isinstance(telem, dict):
                continue
        except Exception:
            continue

        entry['n_with_telemetry'] += 1
        entry['all']['n'] += 1

        is_retrieval_failed = (telem.get('retrieval_failed') is True)
        if is_retrieval_failed:
            entry['retrieval_failed_n'] += 1
            split_bucket = None
        else:
            grounded_flag = telem.get('grounded')
            if grounded_flag is True:
                entry['grounded_n'] += 1
                split_bucket = entry['grounded']
                split_bucket['n'] += 1
            elif grounded_flag is False:
                entry['ungrounded_n'] += 1
                split_bucket = entry['ungrounded']
                split_bucket['n'] += 1
            else:
                split_bucket = None

        tot_ms = _to_numeric(telem.get('total_ms'))
        if tot_ms is not None:
            entry['all']['total_ms'].append(tot_ms)
            if split_bucket is not None:
                split_bucket['total_ms'].append(tot_ms)

        gen_ms = _to_numeric(telem.get('generation_ms'))
        if gen_ms is not None:
            entry['all']['generation_ms'].append(gen_ms)
            if split_bucket is not None:
                split_bucket['generation_ms'].append(gen_ms)

        thm_ms = _to_numeric(telem.get('theme_ms'))
        if thm_ms is not None:
            entry['all']['theme_ms'].append(thm_ms)
            if split_bucket is not None:
                split_bucket['theme_ms'].append(thm_ms)

        toks = _to_numeric(telem.get('total_tokens'))
        if toks is None:
            toks = _to_numeric(telem.get('tokens'))
        if toks is not None:
            entry['all']['tokens'].append(toks)
            if split_bucket is not None:
                split_bucket['tokens'].append(toks)

    result = {}
    for rtype, entry in sorted(grouped.items()):
        result[rtype] = {
            'rows_total': entry['rows_total'],
            'n_with_telemetry': entry['n_with_telemetry'],
            'grounded_n': entry['grounded_n'],
            'ungrounded_n': entry['ungrounded_n'],
            'retrieval_failed_n': entry['retrieval_failed_n'],
            'all': _summarize_bucket(entry['all']),
            'grounded': _summarize_bucket(entry['grounded']),
            'ungrounded': _summarize_bucket(entry['ungrounded']),
        }
    return result


def _fmt_num(val):
    if val is None:
        return "N/A"
    formatted = f"{val:.4f}".rstrip('0').rstrip('.')
    return formatted if formatted else "0"


def _fmt_pair(med, p95):
    if med is None and p95 is None:
        return "N/A"
    return f"{_fmt_num(med)} / {_fmt_num(p95)}"


def _fmt_n(n):
    return f"{n} (n<20)" if n < 20 else str(n)


def format_telemetry_report(stats):
    """Format aggregated telemetry statistics as an honest, readable text table."""
    lines = []
    if not stats:
        lines.append("No resources found.")
        lines.append("Latency stats cover successful generations only.")
        return "\n".join(lines)

    width = 136
    lines.append("=" * width)
    lines.append("                                           RESOURCE TELEMETRY REPORT")
    lines.append("=" * width)
    header = (
        f"{'Resource Type':<24} | {'Rows Total':<10} | {'n Telemetry':<14} | {'Grounded n':<12} | "
        f"{'Ungrounded n':<14} | {'Total ms (Med/P95)':<20} | {'Gen ms (Med/P95)':<18} | "
        f"{'Theme ms Med':<12} | {'Avg Tokens':<10}"
    )
    lines.append(header)
    lines.append("-" * width)

    for rtype, data in sorted(stats.items()):
        all_b = data['all']
        lines.append(
            f"{rtype:<24} | {data['rows_total']:<10} | {_fmt_n(data['n_with_telemetry']):<14} | "
            f"{_fmt_n(data['grounded_n']):<12} | {_fmt_n(data['ungrounded_n']):<14} | "
            f"{_fmt_pair(all_b['total_ms_med'], all_b['total_ms_p95']):<20} | "
            f"{_fmt_pair(all_b['generation_ms_med'], all_b['generation_ms_p95']):<18} | "
            f"{_fmt_num(all_b['theme_ms_med']):<12} | {_fmt_num(all_b['avg_tokens']):<10}"
        )
        for split_name in ('grounded', 'ungrounded'):
            sb = data[split_name]
            if sb['n'] == 0:
                continue
            label = f"  [{split_name}]"
            g_col = _fmt_n(sb['n']) if split_name == 'grounded' else "-"
            u_col = _fmt_n(sb['n']) if split_name == 'ungrounded' else "-"
            lines.append(
                f"{label:<24} | {'-':<10} | {_fmt_n(sb['n']):<14} | "
                f"{g_col:<12} | {u_col:<14} | "
                f"{_fmt_pair(sb['total_ms_med'], sb['total_ms_p95']):<20} | "
                f"{_fmt_pair(sb['generation_ms_med'], sb['generation_ms_p95']):<18} | "
                f"{_fmt_num(sb['theme_ms_med']):<12} | {_fmt_num(sb['avg_tokens']):<10}"
            )

        if data.get('retrieval_failed_n', 0) > 0:
            lines.append(
                f"{'  [retrieval_failed]':<24} | {'-':<10} | {_fmt_n(data['retrieval_failed_n']):<14} | "
                f"{'-':<12} | {'-':<14} | "
                f"{'-':<20} | "
                f"{'-':<18} | "
                f"{'-':<12} | {'-':<10}"
            )

    lines.append("=" * width)
    lines.append("Latency stats cover successful generations only.")
    return "\n".join(lines)


def run_report():
    app = create_app()
    with app.app_context():
        rows = [(r.resource_type, r.telemetry_json) for r in Resource.query.all()]
        stats = aggregate_telemetry_stats(rows)
        print(format_telemetry_report(stats))


if __name__ == '__main__':
    run_report()
