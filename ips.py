import ipaddress
import os
import re
import sys
import time
from collections import defaultdict

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ============================================
# 基础配置
# ============================================

prefer_port = True  # ✅ 是否优先显示带端口的 IP（True=带端口排前）

# 抓取到少于这个数量就判定为源站异常，保留旧 ip.txt 不覆盖
MIN_IP_COUNT = 20

urls = [
    'https://api.uouin.com/cloudflare.html',
    'https://ip.164746.xyz',
    'https://ipdb.api.030101.xyz/?type=bestcf&country=true',
    # cf.090227.xyz 根路径已抓不到 IP，改用分运营商接口（移动/联通/电信）
    'https://cf.090227.xyz/cmcc',
    'https://cf.090227.xyz/cu',
    'https://cf.090227.xyz/ct',
    # 原 addressesapi.090227.xyz 两个地址已 404，换 cmliu 官方优选列表
    'https://raw.githubusercontent.com/cmliu/WorkerVless2sub/main/addressesapi.txt',
    'https://raw.githubusercontent.com/ymyuuu/IPDB/refs/heads/main/bestcf.txt',
]
zip_data_url = "https://zip.cm.edu.kg/all.txt"

zip_target_regions = ["JP", "SG", "KR", "HK"]
zip_count_per_region = 30

# ✅ 改进的 IP+端口匹配
ip_pattern = r'\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?'

# 地区关键词（zip 源和 GitHub 源共用，补全 SG/HK/TW）
REGION_KEYS = {
    "JP": ["JP", "Japan", "日本"],
    "SG": ["SG", "Singapore", "新加坡"],
    "KR": ["KR", "Korea", "韩国"],
    "HK": ["HK", "Hong Kong", "香港"],
    "TW": ["TW", "Tai Wang", "台湾", "台北", "TYP", "TP"],
}

# ============================================
# GitHub 多源配置
# ============================================

github_sources = [
    "https://raw.githubusercontent.com/JiangXi9527/CNJX/refs/heads/main/test-ip.txt",
    "https://raw.githubusercontent.com/chris202010/yxip/refs/heads/main/city.txt",
]
github_targets = {
    "SG": 30,
    "JP": 20,
    "KR": 20,
    "HK": 20,
    "TW": 20,
}

# ============================================
# 全局 requests Session（带重试）
# ============================================

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/126.0 Safari/537.36",
})

retries = Retry(
    total=3,  # 重试次数
    backoff_factor=2,  # 每次重试延迟递增
    status_forcelist=[429, 500, 502, 503, 504],
)

adapter = HTTPAdapter(max_retries=retries)
session.mount("https://", adapter)
session.mount("http://", adapter)


def safe_get(url, timeout=(5, 30)):
    """带容错与重试的请求函数"""
    try:
        resp = session.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp
    except requests.exceptions.Timeout:
        print(f"⏰ 请求超时: {url}")
    except requests.exceptions.RequestException as e:
        print(f"❌ 请求失败: {url} | 原因: {e}")
    return None


def valid_ip_port(value):
    """校验 IP 合法性：公网 IPv4，端口 1-65535。过滤掉网页里误匹配的数字。"""
    ip, _, port = value.partition(":")
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version != 4 or not addr.is_global:
        return False
    if port and not (port.isdigit() and 1 <= int(port) <= 65535):
        return False
    return True


def extract_ips(text):
    return [m for m in re.findall(ip_pattern, text) if valid_ip_port(m)]


# ============================================
# 从 zip.cm.edu.kg 获取地区数据
# ============================================

def fetch_zip_region_ips(url, regions, n_each=30):
    print(f"正在从 {url} 获取指定地区数据...")
    resp = safe_get(url, timeout=(5, 40))
    if not resp:
        print(f"⚠️ 无法访问 {url}，跳过该数据源。")
        return {r: [] for r in regions}

    lines = resp.text.splitlines()
    results = {r: [] for r in regions}

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        for region in regions:
            keys = REGION_KEYS.get(region, [region])
            if any(k.lower() in stripped.lower() for k in keys):
                for m in extract_ips(stripped):
                    if m not in results[region] and len(results[region]) < n_each:
                        results[region].append(m)
                break
        if all(len(results[r]) >= n_each for r in regions):
            break

    print("✅ 获取完毕：")
    for r in regions:
        print(f" {r}: {len(results[r])} 条")
    return results


# ============================================
# 从多个 GitHub 源提取各地区 IP
# ============================================

def fetch_github_region_ips(sources, targets):
    print("正在从 GitHub 源获取多地区 IP（含端口）...")
    results = {r: [] for r in targets.keys()}

    for src in sources:
        print(f"🔹 检索源: {src}")
        resp = safe_get(src)
        if not resp:
            continue

        for line in resp.text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            for region, keys in REGION_KEYS.items():
                if region not in targets:
                    continue
                if any(k.lower() in stripped.lower() for k in keys):
                    for m in extract_ips(stripped):
                        if m not in results[region] and len(results[region]) < targets[region]:
                            results[region].append(m)
                    break
        time.sleep(0.3)

    for r, ips in results.items():
        print(f"✅ {r}: 共获取 {len(ips)} 个 IP（含端口）")
    return results


def load_cache():
    """从旧 ip.txt 读缓存：ip -> 地区#ISP，避免重复查 ip-api。"""
    cache = {}
    if not os.path.exists("ip.txt"):
        return cache
    with open("ip.txt", "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if "#" not in line:
                continue
            parts = line.split("#")
            if len(parts) == 3:
                ip, location, isp = parts
                if "-" in location:
                    location = location.split("-")[0]
                cache[ip] = f"{location}#{isp}"
            elif len(parts) == 2:
                ip, location = parts
                if "-" in location:
                    location = location.split("-")[0]
                cache[ip] = f"{location}#未知ISP"
    return cache


def get_ip_info(ip):
    try:
        ip_no_port = ip.split(":")[0]
        r = safe_get(f"http://ip-api.com/json/{ip_no_port}?lang=zh-CN", timeout=(3, 8))
        if not r:
            return "查询失败#未知ISP"
        data = r.json()
        if data.get("status") == "success":
            location = f"{data.get('country', '')} {data.get('regionName', '')}".strip()
            isp = data.get("isp", "未知ISP")
            return f"{location}#{isp}"
        return "未知地区#未知ISP"
    except Exception:
        return "查询失败#未知ISP"


def main():
    cache = load_cache()
    ip_set = set()

    # 普通网页源抓取
    for url in urls:
        resp = safe_get(url)
        if not resp:
            continue
        ip_matches = extract_ips(resp.text)
        ip_set.update(ip_matches)
        print(f"✅ 从 {url} 抓取到 {len(ip_matches)} 个 IP（含端口）")

    # 添加 zip.cm.edu.kg 数据
    zip_region_ips = fetch_zip_region_ips(zip_data_url, zip_target_regions, zip_count_per_region)
    for region, ips in zip_region_ips.items():
        for ip in ips:
            ip_set.add(ip)
            cache[ip] = f"{region}#zip.cm.edu.kg"

    # 添加 GitHub 多源数据
    github_region_ips = fetch_github_region_ips(github_sources, github_targets)
    for region, ips in github_region_ips.items():
        for ip in ips:
            ip_set.add(ip)
            cache[ip] = f"{region}#github"

    # 空保护：抓到的太少说明源站大面积异常，保留旧 ip.txt，本次运行报错退出
    if len(ip_set) < MIN_IP_COUNT:
        print(f"❌ 只抓到 {len(ip_set)} 个 IP，少于阈值 {MIN_IP_COUNT}，"
              f"判定源站异常，保留旧 ip.txt 不覆盖。")
        sys.exit(1)

    # 查询 IP 信息（有缓存的跳过查询，也不用 sleep）
    results = {}
    for ip in sorted(ip_set):
        if ip in cache:
            info = cache[ip]
        else:
            info = get_ip_info(ip)
            time.sleep(0.5)  # ip-api 免费版限速，避免被封
        results[ip] = info

    # 按地区分组 + 编号输出
    grouped = defaultdict(list)
    for ip, info in results.items():
        region, _, isp = info.partition("#")
        grouped[region].append((ip, isp or "未知ISP"))

    # 先写临时文件再原子替换，避免写一半被打断留下残缺 ip.txt
    with open("ip.txt.tmp", "w", encoding="utf-8") as f:
        for region in sorted(grouped.keys()):
            if prefer_port:
                sorted_ips = sorted(grouped[region], key=lambda x: (":" not in x[0], x[0]))
            else:
                sorted_ips = sorted(grouped[region], key=lambda x: x[0])
            for idx, (ip, isp) in enumerate(sorted_ips, 1):
                f.write(f"{ip}#{region}-{idx}#{isp}\n")
            f.write("\n")
    os.replace("ip.txt.tmp", "ip.txt")

    print(f"\n🎯 共保存 {len(results)} 个唯一 IP 地址"
          f"（{'带端口优先' if prefer_port else '普通排序'}，含 zip.cm.edu.kg 与 GitHub 多源数据）。")


if __name__ == "__main__":
    main()
