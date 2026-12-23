#!/usr/bin/env python3
"""GIS荟数据 · GIShui Find Data。检索随包目录快照，只读本地文件。"""
import argparse
import json
import re
import sys
import unicodedata
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlsplit

REF = Path(__file__).resolve().parent.parent / 'references'
GROUPS = [
    ('dem', '高程', '海拔', '数字高程模型', '数字地形模型'),
    ('buildings', 'building', '建筑'), ('height', '楼高', '高度'),
    ('outline', 'footprint', '轮廓'), ('population', '人口'),
    ('统计表', '表格', '数据表'), ('区县级', '县区级', '区县', '县级', '分县'),
    ('watershed', 'river', 'hydrography', '流域', '水体'),
    ('precipitation', 'rainfall', '降水', '降雨'),
    ('landcover', 'land-cover', 'landuse', '土地覆被', '土地覆盖', '土地利用'),
    ('imagery', 'satellite', '遥感', '影像', '航拍', '卫星影像'),
    ('administrative', 'boundary', '行政区划', '行政边界'),
    ('sentinel2', 'sentinel-2', '哨兵2号', '哨兵二号'),
]
TERMS = {word: group for group in GROUPS for word in group}
TERMS.update({
    '地形': ('地形', '高程', 'dem'), '县界': ('行政区划', '省界', '县界'),
    '建筑物': ('建筑物', '建筑', 'building'), '百米': ('100m',),
    '图幅索引': ('图幅', '接图表'), '文档': ('文档', '手册', '指南', '白皮书'),
    '压缩包': ('.zip', '.7z', '.rar', '改后缀为zip'),
    '省界': ('行政区划', '省界', '县界'), '卫星图': ('卫星图', '卫星影像', '影像', '遥感', 'sentinel', 'esri'),
    '七普': ('七普', '第七次人口普查', '人口普查', 'popse'),
    '第七次人口普查': ('第七次人口普查', '人口普查', 'popse'),
    '12.5米': ('12.5米', '12.5m'), '12.5m': ('12.5m', '12.5米'),
    '100米': ('100米', '100m'), '100m': ('100m', '100米'),
    '30米': ('30米', '30m'), '30m': ('30m', '30米'),
    '图源': ('图源', '在线地图服务', '在线地图图源'),
    '在线图源': ('在线图源', '在线地图服务', '在线地图图源', '地图图源'),
    '图源库': ('图源库', '在线地图服务', '在线地图图源'),
    '瓦片': ('瓦片', 'mbtiles', '离线地图'),
    '地震': ('地震', '震中'), '湿地': ('湿地', '湿地空间分布'),
    '土壤': ('土壤', '土壤类型'), '地质': ('地质', '地质图'),
    '铁路': ('铁路', '铁路网', '铁路线路'), '地铁': ('地铁', '轨道交通'),
})
KEYS = set(TERMS) | set('分辨率 地形图 地质图 土壤 植被 流域 边界 湿地 逐日 逐月 水资源 水深 地铁 铁路 行政村 历史 统计年鉴 栅格 矢量 无云 图幅 接图表 全国 中国 分省 全球 水系 长江 黄河 月球 火星 白皮书 教程 手册 常住人口总数 人口总数'.split())
SPLIT = re.compile(r'(\d+(?:\.\d+)?(?:km|m|月)|(?<!\d)(?:19|20)\d{2}年?|[a-z]+[a-z0-9.\-]*|' +
                   '|'.join(re.escape(w) for w in sorted(KEYS, key=len, reverse=True)) + ')')


def normalize(value):
    value = unicodedata.normalize('NFKC', value).lower()
    value = re.sub(r'(?<=\d)\s*(千米|公里)', 'km', value)
    value = re.sub(r'(?<=\d)\s*(米|km|m)', lambda match: 'km' if match[1] == 'km' else 'm', value)
    return re.sub(r'(?<!\d)(\d{2})年', r'20\1年', value)


def clean_query(query):
    text = re.sub(r'^请?(?:使用|用|调用)?\s*[「『“"]?(?:gis荟数据|找数据|gishui\s+find\s+data|\$?gishui-find-data|\$?gis-data-navigator|gis数据不太全)[」』”"]?\s*',
                  '', query.strip(), flags=re.I)
    text = re.sub(r'(?:请)?(?:分别)?(?:列出|给出|告诉我|返回|提供)(?:各自|对应|完整|它们|的|分别|具体|在|\s)*'
                  r'(?:网盘|下载|目录|文件夹|存放)*(?:路径|位置|链接|入口|打开哪个文件夹)[。？?！!\s]*$', '', text)
    text = re.sub(r'(?:分别|各自)?在(?:哪个文件夹|哪一层|哪里|哪儿)[。？?！!\s]*$', '', text)
    text = re.sub(r'^(?:请问|请|帮我|我想|我需要|我要|(?:能否|能|可以)(?=帮我|找|查)|查找|查询|找|查|一下|一份|\s)+', '', text)
    return text.strip(' ，,。？！?!')


def query_terms(query):
    text = normalize(clean_query(query))
    text = text.replace('数据表', '表格').replace('按省', '分省')
    text = re.sub(r'(?:制作|绘制|做|画)(?:一张)?地形图', ' 高程 ', text)
    text = re.sub(r'(?:哪里|哪些地方|哪些区域|哪儿)的?(?:住的?人|居住的?人|人口|人)(?:最|比较|更)?多|人口分布图?', ' 人口栅格 ', text)
    text = text.replace('人口密度图', '人口 栅格 密度')
    if re.search(r'(?:区县|县区|分县|县级)', text):
        text = re.sub(r'各(?=区县|县区|县级)', '', text)
        text = re.sub(r'(常住)?人口(?:总数|数量|总量)', r'人口统计表 \1人口总数 ', text)
    else:
        text = re.sub(r'(常住)?人口总数', r'人口 \1人口总数 ', text)
    text = re.sub(r'(?:在|从)?哪[里儿]?(?:可以|能)?下载|哪里有|需要什么|能直接用来|可以用来|'
                  r'我想要|我想|我需要|我要|有没有|帮我|帮忙|一下|一份|请问|请|查找|查询|检索|搜索|找|(?<!普)查(?!表|看)|'
                  r'下载链接|的数据|数据包|数据|分辨率|提供|的|吗|(?:制作|绘制|做|画)一张|[？?，,、。！!：:]', ' ', text)
    terms = []
    for word in text.split():
        for part in SPLIT.split(word):
            if part and part not in {'年', '包', '有', '和', '与', '及', '以及'}:
                terms.append(re.sub(r'^(\d{4})年$', r'\1', part))
    return list(dict.fromkeys(terms))


PROVINCE = re.compile(r'北京|天津|上海|重庆|河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|河南|湖北|湖南|'
                      r'广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾|内蒙古|广西|西藏|宁夏|新疆|香港|澳门')
MEASURE = re.compile(r'(?:19|20)\d{2}年?|\d+(?:\.\d+)?\s*(?:千米|公里|米|km|m)', re.I)


def split_requests(query):
    text = clean_query(query)
    # 让每张图的查询继承前文说明的共同主题。
    maps = re.split(r'(?:^|[，,。；;])\s*(?:第?[一二三四五六七八九]张(?:图)?|另[一1]张(?:图)?)\s*', text)
    if len(maps) >= 3:
        subject = re.split(r'[。；;，,]|(?:我想|需要)?(?:做|画|绘制)[两二三四五六七八九\d]+张', maps[0])[0]
        return [subject + ' ' + re.sub(r'^(?:用于|用来|想)?(?:看|展示|对比|比较|分析|显示|反映)', '', goal.strip())
                for goal in maps[1:] if goal.strip()]
    # “区县级矢量与表格”是同一份资料。
    text = re.sub(r'矢量\s*(?:和|与|及)\s*(?=统计表|表格)', '矢量 ', text)
    parts = re.split(r'以及|还有|并且|同时|[、；;]|(?<![郑呼共])和(?!田)|与|(?<!涉)及|[,，](?=\s*(?:再|另|还|帮我|查找))', text)
    requests = []
    for part in parts:
        part = clean_query(re.sub(r'^(?:再|另|还)(?=帮我|需要|想|查|找)', '', part.strip(' ，,')))
        if not query_terms(part):
            continue
        if requests and part in ('高度', '楼高', '轮廓') and '建筑' in requests[-1]:
            part = requests[-1].split('建筑', 1)[0] + '建筑' + part
        if requests and part in ('水系', '边界', '水系矢量', '边界矢量') and '流域' in requests[-1]:
            part = requests[-1].split('流域', 1)[0] + '流域' + part
        if requests and '七普' in requests[-1] and re.fullmatch(r'(?:全国)?(?:区县级|分县)?(?:人口)?(?:统计表|表格|栅格)(?:数据)?', part):
            part = '七普' + part
        if requests and MEASURE.fullmatch(part) and not MEASURE.search(requests[-1]):
            requests[-1] += ' ' + part
            continue
        # 逗号也可用于分隔同一项的关键词，仅当各段都有主题时拆分。
        clauses = [s.strip() for s in re.split('[,，]', part) if query_terms(s)]
        if len(clauses) > 1 and all(any(t in TERMS or t in {'水系', 'osm'}
                                        for t in query_terms(s)) for s in clauses):
            requests.extend(clauses)
        else:
            requests.append(part)
    # “四川和云南的高程”“2024年和2026年行政区划”共享句末的主题。
    for i in range(len(requests) - 2, -1, -1):
        for pattern in (PROVINCE, MEASURE):
            left = pattern.fullmatch(requests[i])
            right = pattern.match(requests[i + 1])
            if left and right:
                requests[i] += requests[i + 1][right.end():]
                break
    return requests


def aliases(term):
    return TERMS.get(term, (term,))


def term_matches(term, name):
    if re.fullmatch(r'\d+(?:\.\d+)?(?:km|m|月)?', term):
        return bool(re.search(r'(?<![\d.])' + re.escape(term) + r'(?!\d)', name))
    return any(alias in name for alias in aliases(term))


def load_file(name):
    try:
        data = json.loads((REF / name).read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError) as error:
        raise ValueError(f'缺少 {name} 或文件无法读取。请重新解压完整 Skill 包，保留 references 文件夹；也可直接打开 references/catalog.md。') from error


def valid_link(info):
    if info.get('status') != 'active' or not info.get('url'):
        return False
    hosts = {'baidu': 'pan.baidu.com', 'quark': 'pan.quark.cn'}
    url = urlsplit(info['url'])
    return (url.scheme == 'https' and url.netloc == hosts.get(info.get('platform'))
            and re.fullmatch(r'/s/[\w-]+', url.path) and not url.fragment
            and (not url.query or url.query == 'pwd=' + info.get('pwd', ''))
            and (not info.get('pwd') or re.fullmatch(r'[a-zA-Z0-9]{4}', info['pwd'])))


def read_index():
    catalog = load_file('catalog.json')
    links = load_file('share-links.json')
    categories = catalog.get('categories')
    if (catalog.get('source_collection') != links.get('collection_name') or not isinstance(categories, list)
            or len(categories) != catalog.get('category_count') or len({category['code'] for category in categories}) != len(categories)
            or sum(len(category.get('items', [])) for category in categories) != catalog.get('item_count')):
        raise ValueError('目录与分享信息不匹配。请重新解压同一版本的完整 Skill 包。')
    for category in categories:
        items = category.get('items', [])
        if (len(items) != category.get('item_count') or not category['name'].startswith(category['code'] + '.')
                or len({item['name'] for item in items}) != len(items)):
            raise ValueError('目录条目不完整。请重新解压完整包，或打开 references/catalog.md 查找。')
    active = []
    for key, value in links.get('platforms', {}).items():
        entry = dict(value, platform=key)
        if valid_link(entry):
            active.append(entry)
    if not active:
        raise ValueError('主库链接不存在或格式有误。在公众号「GIS荟」回复 djb 获取入口。')
    links['platforms'] = {entry['platform']: entry for entry in active}
    for key in ('direct_item_links', 'special_channels'):
        links[key] = [dict(entry, platform=entry.get('platform', 'baidu'))
                      for entry in links.get(key, []) if valid_link(dict(entry, platform=entry.get('platform', 'baidu')))]
    return catalog, links


def anchor_terms(terms):
    general = {'全国', '中国', '全球', '世界', '我国', '分省', '矢量', '栅格', '资料', '文件', '合集'}
    return [term for term in terms if term not in general and
            not re.fullmatch(r'(?:(?:19|20)\d{2}年?|\d+(?:\.\d+)?(?:km|m|月))', term)]


def search_one(catalog, query, code):
    terms = query_terms(query)
    anchors = anchor_terms(terms)
    topics = [term for term in anchors if term in TERMS or term in {'水系', '地质图', '教程', '白皮书', '手册'}]
    resolutions = [term for term in terms if re.fullmatch(r'\d+(?:\.\d+)?k?m', term)]
    planets = [term for term in terms if term in {'火星', '月球'}]
    required = topics or anchors or resolutions or terms
    building_query = any(term in TERMS['建筑'] or term == '建筑物' for term in terms)
    elevation_query = any(term in TERMS['dem'] for term in terms)
    results = []
    for category in catalog['categories']:
        if code and category['code'] != code:
            continue
        # A migration notice or empty level remains visible when listing that category.
        category_only = category['code'] == '24' or not category['items']
        for item in ([{}] if category_only else category['items']):
            name = item.get('name', '')
            title = normalize(name or category['name'])
            if category['code'] == '24':
                title += ' 在线地图服务'
            missing = [term for term in terms if not term_matches(term, title)]
            if query and normalize(query) == normalize(name):
                missing = []
            if not code:
                if not any(term not in missing for term in required):
                    continue
                if any(term in missing for term in planets) or (not planets and category['code'] == '17' and topics):
                    continue
                if elevation_query and not term_matches('dem', title):
                    continue
                if building_query and not elevation_query and (category['code'] == '01' or not term_matches('建筑', title)):
                    continue
            score = sum(term_matches(term, title) for term in terms)
            score += 2 * sum(term not in missing for term in topics)
            if category['code'] == '22' and 'osm' in terms:
                score += 1
            if category['code'] == '31' and any(term in TERMS['影像'] for term in terms):
                score += 1
            results.append(dict(category=category['name'], category_code=category['code'],
                                path=category['name'] + ('/' + name if name else ''), name=name,
                                is_dir=item.get('is_dir', True),
                                size_human=item.get('size_human', '一级目录'),
                                updated=item.get('updated', category['updated']),
                                hint=item.get('hint', ''), missing=missing, score=score))
    results.sort(key=lambda result: (-result['score'], len(result['missing']), result['path']))
    if results and not code:
        best = min(len(result['missing']) for result in results)
        results = [result for result in results if len(result['missing']) == best]
        if best and topics:
            best_topics = min(len(set(topics).intersection(result['missing'])) for result in results)
            results = [result for result in results if len(set(topics).intersection(result['missing'])) == best_topics]
    return results, resolutions


def search(catalog, links, query, code, limit):
    # 优先保留原始目录名中的连接词。
    literal = normalize(clean_query(query))
    single = code or not literal or any(literal in normalize(item['name']) for category in catalog['categories']
                                       for item in category['items'])
    requests = [query] if single else split_requests(query) or [query]
    requests = list(dict.fromkeys(requests))
    matches = [search_one(catalog, part, code) for part in requests]
    # 优先给每个需求留一个位置，再按相关性轮流补齐。
    ordered = {}
    for row in zip_longest(*(items for items, _ in matches)):
        for item in row:
            if item:
                ordered.setdefault(item['path'], item)
    results = list(ordered.values())
    shown = results if code else results[:limit]
    codes = {result['category_code'] for result in shown}
    paths = {result['path'] for result in shown}
    groups = []
    for part, (items, resolutions) in zip(requests, matches):
        visible = [item for item in items if item['path'] in paths]
        unresolved = [term for term in resolutions if items and all(term in item['missing'] for item in items)]
        groups.append(dict(query=part, total_matches=len(items), shown=len(visible), results=visible,
                           partial=bool(items and items[0]['missing']), unconfirmed_resolutions=unresolved))
    data = dict(query=query, scanned_at=catalog['scanned_at'], total_matches=len(results), shown=len(shown),
                unconfirmed_resolutions=list(dict.fromkeys(term for g in groups for term in g['unconfirmed_resolutions'])),
                results=shown, partial=bool(shown) and any(g['partial'] or not g['shown'] for g in groups),
                share_links=links['platforms'] if codes - {'24'} else {},
                direct_item_links=[entry for entry in links['direct_item_links']
                                   if entry['category'] + '/' + entry['item'] in paths],
                special_channels=[entry for entry in links['special_channels']
                                  if entry['match_category_code'] in codes])
    if len(groups) > 1:
        data['groups'] = groups
    return data


def link_text(info):
    text = info['url']
    if info.get('pwd'):
        text += '（网盘提取码 ' + info['pwd'] + '）'
    return text


def show_links(data, links):
    for entry in data.get('special_channels', []):
        print('打开分享杂项', link_text(entry), '进入', entry['remote_path'])
    for entry in data.get('direct_item_links', []):
        print(entry['item'], '直达', link_text(entry))
    if data.get('share_links'):
        for entry in data['share_links'].values():
            print(entry['label'], link_text(entry))
        print('打开分享后按编号逐层查找。主库入口失效时，在公众号「GIS荟」回复', links['wechat_keyword'])


def show_group(data, scanned_at):
    if not data['shown']:
        if data['total_matches']:
            print('已达到显示上限，请增大 --max 或单独查询这一项。')
        else:
            print(scanned_at, '的快照未找到匹配项。请试用更短的词，或运行 --categories 查看目录。')
        return
    if data['unconfirmed_resolutions']:
        print('快照未确认符合 ' + '、'.join(data['unconfirmed_resolutions']) + ' 分辨率的结果。下列其他规格仅供参考。')
    label = '相关候选，以下条件尚未确认' if data['partial'] else '目录匹配'
    print(f"{scanned_at} 快照：{label}，显示 {data['shown']}/{data['total_matches']} 条。")
    for result in data['results']:
        if result['category_code'] == '24':
            print('在线图源已迁移，请在公众号「GIS荟」回复 杂杂项 获取入口。')
        else:
            print('- ' + result['path'] + '（' + result['size_human'] + '）')
            if not result['name']:
                print('  快照缺少二级明细，请打开主库查看该目录。')
            if result['hint']:
                print(' ' + result['hint'])
        missing = [term for term in result['missing'] if term not in data['unconfirmed_resolutions']]
        if missing:
            print('  请在网盘目录内核实：' + '、'.join(missing))
    if any(item['name'].lower().endswith(('.zip', '.rar', '.7z')) for item in data['results']):
        print('下载齐全部分卷后解压副本。若提示输入密码，用 --links 查看已知解压说明，或查看同目录说明文件。')


def show_results(data, links):
    for group in data.get('groups', [data]):
        if 'groups' in data:
            print('【' + group['query'] + '】')
        show_group(group, data['scanned_at'])
    show_links(data, links)


def main():
    parser = argparse.ArgumentParser(description='GIS荟数据 · GIShui Find Data · 离线查找 GIS荟 网盘目录，例如 全国 12.5米 高程')
    parser.add_argument('query', nargs='*', help='一个或多个关键词')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--categories', action='store_true', help='列出一级目录')
    modes.add_argument('--list', dest='code', help='列出整类，例如 07')
    modes.add_argument('--links', action='store_true', help='显示分享入口与解压提示')
    parser.add_argument('--max', default='5', help='关键词检索最多显示几项，默认 5')
    parser.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args()
    query = ' '.join(args.query).strip()
    if not re.fullmatch(r'[1-9][0-9]{0,5}', args.max):
        parser.error('--max 请填写正整数，例如 --max 5。')
    if query and (args.code is not None or args.categories or args.links):
        parser.error('请单独输入关键词，或使用 --list、--links、--categories。')
    if not query and args.code is None and not args.links and not args.categories:
        parser.print_help()
        return
    catalog, links = read_index()
    if args.links:
        data = dict(links, share_links=links['platforms'])
        if not args.json:
            show_links(data, links)
            for item in links['unzip_passwords']:
                print(item['path'], '解压密码', item['archive_code'], item.get('note', ''))
    elif args.categories:
        data = [{key: category[key] for key in ('code', 'name', 'item_count')}
                for category in catalog['categories']]
        if not args.json:
            print(catalog['scanned_at'], '快照包含', len(data), '个一级目录，含目录说明与迁移记录。')
            for item in data:
                print(item['name'], item['item_count'] if item['item_count'] else '明细待核实')
    else:
        code = args.code
        if code is not None:
            if not re.fullmatch(r'[0-9]{1,2}', code) or code.zfill(2) not in {item['code'] for item in catalog['categories']}:
                parser.error('没有这个目录编号。运行 --categories 查看现有编号，例如 --list 07。')
            code = code.zfill(2)
        data = search(catalog, links, query, code, int(args.max))
        if args.json and code:
            data.update(next(category for category in catalog['categories'] if category['code'] == code))
        if not args.json:
            show_results(data, links)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        message = str(error) if isinstance(error, ValueError) and str(error).startswith(('缺少 ', '目录与', '目录条目', '主库链接')) else '索引文件损坏或格式不兼容。请重新解压完整包，或用文本编辑器打开 references/catalog.md。'
        print(message, file=sys.stderr)
        sys.exit(2)
