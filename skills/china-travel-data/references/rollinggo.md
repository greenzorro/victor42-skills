# RollingGo 酒店 API

酒店报价源。海外库存与价格是强项，国内也能拿到县级城市与景区周边主流酒店的实时报价。

## 定位

补充源，专管酒店这一段：

- **海外酒店（日本、东南亚、欧美等）**：覆盖与价格优势明显，是这一档的首选
- **国内酒店**：常规选店够用，县城与景区周边主流酒店、连锁与大量民宿都有实时报价
- **能回答**：有没有房、房型、含税价、含早、取消政策、地址与设施
- **不能回答**：开业 / 装修时间、精确床宽（米/厘米）、用户评分与评价数、差评率——这些要另找来源

国内若需要穷尽所有可选房源，或要上面那几个维度，同程 `/hotelResource` 只到酒店级起步价，也不够用；以携程页面为准。

## 网关与调用

```
POST https://mcp.rollinggo.ai/mcp
```

MCP Streamable HTTP，直接发 JSON-RPC 2.0 请求即可，不需要启动 MCP 客户端，`Mcp-Session-Id` 也非必需。

必需请求头：

```
Authorization: Bearer {your_api_key}
Content-Type: application/json
Accept: application/json, text/event-stream
```

请求体：

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": { "name": "<工具名>", "arguments": { } }
}
```

成功时 HTTP 200：

```json
{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"<业务 JSON 字符串>"}]}}
```

业务数据在 `result.content[0].text` 里，是**字符串**，要再 `json.loads` 一次。`method: "tools/list"` 可取实时工具列表与 schema。

## 认证

- 形态：`mcp_` 前缀的静态 key
- 获取：按官方文档（https://github.com/RollingGo-AI/RollingGo-hotel-MCP-CN）在平台注册后签发
- 连通性验证：`tools/list`，或 `tools/call` → `getHotelSearchTags`（`arguments: {}`）
- 失效表现：鉴权失败或额度不足时，`result.isError` 为真且 text 里给出原因；此时重新申领

key 从环境变量读（如 `ROLLINGGO_API_KEY`），不要写进代码、对话或共享文档。

## 工具

| 工具 | 作用 | 必填 | 常用可选 |
|---|---|---|---|
| `searchHotels` | 按目的地、日期、星级、预算初筛候选并给最低参考价 | `originQuery`、`place`、`placeType` | `checkInParam`（`checkInDate`、`stayNights`、`adultCount`）、`filterOptions`（`starRatings`、`distanceInMeter`）、`hotelTags`（`maxPricePerNight`、`preferredBrands`、`requiredTags`）、`localeParam`（`currency`、`language`）、`size`（默认 5，最大 10）、`nextPageToken` |
| `getHotelDetail` | 单家酒店的实时房型、含税价、库存、含早、取消政策 | `hotelId` 或 `name`（优先 `hotelId`） | `dateParam`（`checkInDate`、`checkOutDate`）、`occupancyParam`（`adultCount`、`childCount`、`childAgeDetails`、`roomCount`）、`filter`（`cancelPolicy`：`CANCELABLE` / `NON_CANCELABLE`；`mealType`：`WITH_BREAKFAST` / `SINGLE_BREAKFAST` / `DOUBLE_BREAKFAST` / `NO_MEAL`；`matchMode`：`ALL` / `ANY`）、`localeParam` |
| `getHotelStaticInfo` | 酒店静态介绍，不含实时房价与库存，不需要日期 | `hotelId` 或 `name` | `categories`（`basic`、`location`、`policy`、`facilities`、`images`、`tags`）、`localeParam`（`language`：`ZH` / `JA` / `EN`） |
| `getHotelSearchTags` | 当前可用的筛选标签元数据 | 无 | — |

## 返回字段边界

- **`getHotelDetail`（房型级）**：`roomName`、`averagePrice`、`bedTypeDescription`（只有床型与数量，如 `"1 大床"` / `"2 单人床"`，**没有床宽尺寸**）、`mealAmount` / `mealTypeStr`、`cancelPolicy`、`cancelable`，以及 `roomInfo`（`hasWindow` 布尔值、`size` 面积、`maxOccupancy`、`hasWifi`、`images`）；**不含**房型级禁烟字段
- **`getHotelStaticInfo`（酒店级）**：简介、地址与经纬度、入住退房时间、儿童加床政策、`facilities`（含酒店级「无烟楼层」/「公共区域禁烟」/「吸烟区」）；**不含**开业时间、装修时间、用户评分、评价总数与差评数据

## 使用要点

1. **`place` 与 `placeType` 要匹配**。`placeType` 可选 `city`、`airport`、`point_of_interest`、`train_station`、`subway_station`、`hotel`、`district`/`county`、`detailed address`。搜城市带上国家或省名（`"Tokyo Japan"`、`"云南 大理"`）；搜地标或区域带上城市名。
2. **两段式查价**。先 `searchHotels` 筛候选、拿到 `hotelId`（顺带 `bookingUrl`、`price.lowestPrice`），再 `getHotelDetail` 查该店指定日期的分房型报价、含早与免费取消规则。别指望一次调用拿到房型级明细。
3. **亲子出行用原生参数**。`getHotelDetail` 的 `occupancyParam` 支持 `childCount` 与 `childAgeDetails`（如 `[4]`），与 `adultCount` 一起传，才能拿到准确的亲子房型与加床政策。
4. **币种与语言**。`localeParam.currency` 默认 `CNY`，支持 `JPY`、`USD`、`EUR` 等 25 种；`localeParam.language` 支持 `ZH` / `JA` / `EN`。

## 坑

- **区域搜索会默认滤掉无报价的酒店**：国内部分精品民宿在 B2B 通道没有实时库存，就不会出现在 `searchHotels` 结果里。这时按酒店名定向核验：`placeType: "hotel"` + `name`。
- **排序与国内习惯不一致**：不要默认第一条最合适；必要时翻完 `nextPageToken` 全页再筛。
- **`size` 最大 10**：候选多时得分页取，不能靠调大 `size` 一次拿全。
- **静态信息不替代实时报价**：`getHotelStaticInfo` 不需要日期，价格信息一概没有；报价必须走 `getHotelDetail`。
- **房型级信息有缺口**：床宽、房型级禁烟、开业装修年份、评分与评价数都不返回，别从这些字段反推；需要时如实告知使用者去平台页核对。
- **JSON-RPC 双层解析**：HTTP 200 不代表业务成功，要判 `result.isError`，再解析 `result.content[0].text` 里的业务 JSON。

## 示例

```python
import json, os, urllib.request

API_KEY = os.environ["ROLLINGGO_API_KEY"]
URL = "https://mcp.rollinggo.ai/mcp"

def call(tool: str, arguments: dict) -> dict:
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode())["result"]
    if result.get("isError"):
        raise RuntimeError(result["content"][0]["text"])
    return json.loads(result["content"][0]["text"])

hotels = call("searchHotels", {
    "originQuery": "Tokyo 4-star hotels on 2026-12-20",
    "place": "Tokyo Japan",
    "placeType": "city",
    "checkInParam": {"checkInDate": "2026-12-20", "stayNights": 1, "adultCount": 2},
    "filterOptions": {"starRatings": [4.0, 4.5]},
    "localeParam": {"currency": "CNY", "language": "ZH"},
    "size": 5,
})
```

```bash
curl -s -X POST "https://mcp.rollinggo.ai/mcp" \
  -H "Authorization: Bearer $ROLLINGGO_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"getHotelSearchTags","arguments":{}}}'
```
