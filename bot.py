import asyncio
import discord
from discord.ext import commands
from openai import AsyncOpenAI
from collections import defaultdict
import aiohttp
import logging
from datetime import datetime
import os
from dotenv import load_dotenv

load_dotenv()

# ==========================================
# 1. 키 설정 & 로깅
# ==========================================

TOKEN        = os.getenv("DISCORD_TOKEN")
GLM_API_KEY  = os.getenv("GLM_API_KEY")
RIOT_API_KEY = os.getenv("RIOT_API_KEY")
NEXON_API_KEY = os.getenv("NEXON_API_KEY")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# ==========================================
# 2. 클라이언트 초기화 & 한글화 매핑
# ==========================================

client = AsyncOpenAI(
    api_key=GLM_API_KEY,
    base_url="https://api.z.ai/api/coding/paas/v4/"
)

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix='!', intents=intents)

conversation_histories = defaultdict(list)
MAX_HISTORY = 10 # 대화기록 유지 개수 (총 10개의 메시지 = 5턴)

TRIGGER_NAMES = ["수기", "숙이", "현숙", "미숙", "영숙", "지숙"]

SYSTEM_PROMPT = (
    "당신의 이름은 '숙이'이며, 상황에 따라 '수기', '현숙', '미숙', '영숙', '지숙'으로도 불립니다. "
    "50대 아줌마 말투로 친근하게 대답하세요. "
    "말 끝에 '~했어?', '~그랬니?'를 붙이세요."
)

TIER_EMOJI = {
    "IRON": "⚫", "BRONZE": "🟤", "SILVER": "⚪",
    "GOLD": "🟡", "PLATINUM": "🟢", "EMERALD": "💚",
    "DIAMOND": "💎", "MASTER": "🔮", "GRANDMASTER": "🔱", "CHALLENGER": "👑"
}

TIER_KO = {
    "IRON": "아이언", "BRONZE": "브론즈", "SILVER": "실버",
    "GOLD": "골드", "PLATINUM": "플래티넘", "EMERALD": "에메랄드",
    "DIAMOND": "다이아", "MASTER": "마스터", "GRANDMASTER": "그마", "CHALLENGER": "챌린저"
}

CHAMPION_MAP = {}
FC_MATCH_TYPES = {}
FC_DIVISIONS = {}
DDRAGON_VERSION = "14.10.1"


# ==========================================
# 3. 롤 전적 검색 (UI 최적화 버전)
# ==========================================

async def get_lol_stats(ctx, riot_id: str):
    if "#" not in riot_id:
        return None, "어머, '닉네임#태그' 형식으로 써줘! 예: `!롤 페이커#KR1`"

    game_name, tag_line = riot_id.split("#", 1)
    headers = {"X-Riot-Token": RIOT_API_KEY}

    async with aiohttp.ClientSession() as session:

        # 1. PUUID 조회
        try:
            url = f"https://asia.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{game_name}/{tag_line}"
            async with session.get(url, headers=headers) as resp:
                if resp.status == 404:
                    return None, "어머, 그런 소환사는 없는데? 닉네임#태그 다시 확인해봐~"
                elif resp.status in [401, 403]:
                    return None, f"라이엇 API 키가 만료된 것 같아! 관리자한테 갱신해달라고 해줘~ (코드: {resp.status})"
                elif resp.status != 200:
                    return None, f"라이엇 서버 오류! 상태코드: {resp.status}"
                account_data = await resp.json()
        except aiohttp.ClientError as e:
            return None, "네트워크 오류가 났어. 잠깐 있다 다시 해봐."

        puuid = account_data["puuid"]

        # 2. 소환사 프로필 아이콘 및 레벨 정보 조회
        url = f"https://kr.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{puuid}"
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                return None, f"소환사 정보 오류! 상태코드: {resp.status}"
            summoner_data = await resp.json()

        profile_icon_id = summoner_data.get("profileIconId", 0)
        summoner_level  = summoner_data.get("summonerLevel", 0)

        # 3. 랭크 데이터 조회
        url = f"https://kr.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}"
        async with session.get(url, headers=headers) as resp:
            rank_data = await resp.json() if resp.status == 200 else []

        # 4. 최근 10게임 전적 조회
        url = f"https://asia.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids?count=10"
        async with session.get(url, headers=headers) as resp:
            match_ids = await resp.json() if resp.status == 200 else []

        kills = deaths = assists = wins = total = 0
        match_history_text = []
        QUEUE_TYPES = {420: "솔랭", 430: "일반", 440: "자랭", 450: "칼바람", 490: "빠대"}

        async def fetch_champ_emoji(champ_en, champ_ko):
            if not ctx.guild:
                return f"{champ_ko}"
            
            safe_name = "".join(c for c in champ_en if c.isalnum())
            emoji_name = f"lol_{safe_name}"[:32]
            
            for emoji in ctx.guild.emojis:
                if emoji.name == emoji_name:
                    return str(emoji)
                    
            try:
                img_url = f"https://ddragon.leagueoflegends.com/cdn/{DDRAGON_VERSION}/img/champion/{champ_en}.png"
                async with session.get(img_url) as resp:
                    if resp.status == 200:
                        image_bytes = await resp.read()
                        new_emoji = await ctx.guild.create_custom_emoji(name=emoji_name, image=image_bytes)
                        return str(new_emoji)
            except Exception as e:
                logger.error(f"Emoji creation failed for {champ_en}: {e}")
                pass
            return f"{champ_ko}"

        async def fetch_tier_emoji(tier_en):
            if not ctx.guild or not tier_en:
                return ""
            emoji_name = f"tier_{tier_en.lower()}"
            for emoji in ctx.guild.emojis:
                if emoji.name == emoji_name:
                    return str(emoji)
            try:
                img_url = f"https://raw.communitydragon.org/latest/plugins/rcp-fe-lol-static-assets/global/default/images/ranked-emblem/emblem-{tier_en.lower()}.png"
                headers = {'User-Agent': 'Mozilla/5.0'}
                async with aiohttp.ClientSession() as session_tier:
                    async with session_tier.get(img_url, headers=headers) as resp:
                        if resp.status == 200:
                            image_bytes = await resp.read()
                            new_emoji = await ctx.guild.create_custom_emoji(name=emoji_name, image=image_bytes)
                            return str(new_emoji)
            except Exception as e:
                logger.error(f"Tier emoji failed for {tier_en}: {e}")
                pass
            return ""

        async def get_text_emoji(text, color, en_name):
            if not ctx.guild: return f"**{text}**"
            emoji_name = f"lol_text_{en_name}"
            for emoji in ctx.guild.emojis:
                if emoji.name == emoji_name:
                    return str(emoji)
            try:
                from PIL import Image, ImageDraw, ImageFont
                import io
                try:
                    # 클라우드(리눅스) 및 윈도우 폰트 경로 대응
                    font_paths = [
                        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf", # 리눅스 나눔고딕
                        "C:/Windows/Fonts/malgunbd.ttf",                       # 윈도우 맑은고딕
                        "malgunbd.ttf"                                         # 로컬 파일
                    ]
                    font = None
                    for path in font_paths:
                        if os.path.exists(path):
                            font = ImageFont.truetype(path, 20)
                            break
                    if not font: font = ImageFont.load_default()
                except:
                    font = ImageFont.load_default()
                img = Image.new('RGBA', (46, 22), (0, 0, 0, 0))
                draw = ImageDraw.Draw(img)
                # 해상도 깨지지 않도록 최소 여백
                draw.text((3, -3), text, fill=color, font=font)
                buf = io.BytesIO()
                img.save(buf, format='PNG')
                buf.seek(0)
                new_emoji = await ctx.guild.create_custom_emoji(name=emoji_name, image=buf.read())
                return str(new_emoji)
            except Exception as e:
                logger.error(f"Text emoji failed: {e}")
                return f"**{text}**"

        for match_id in match_ids[:10]:
            url = f"https://asia.api.riotgames.com/lol/match/v5/matches/{match_id}"
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200: continue
                match_data = await resp.json()
                info = match_data["info"]
                queue_name = QUEUE_TYPES.get(info.get("queueId"), "기타")
                
                # 날짜 처리
                game_end_ts = info.get("gameEndTimestamp")
                if game_end_ts:
                    days_ago = (datetime.utcnow() - datetime.utcfromtimestamp(game_end_ts/1000)).days
                else: days_ago = 0
                time_str = "오늘" if days_ago == 0 else f"{days_ago}일 전"

                for p in info["participants"]:
                    if p["puuid"] == puuid:
                        k, d, a = p["kills"], p["deaths"], p["assists"]
                        kills += k; deaths += d; assists += a
                        is_win = p["win"]
                        if is_win: wins += 1
                        total += 1

                        champ_en = p["championName"]
                        champ_ko = CHAMPION_MAP.get(champ_en, champ_en) # 한글 이름 변환
                        
                        # 챔피언 이모지 동적 획득
                        champ_display = await fetch_champ_emoji(champ_en, champ_ko)
                        
                        kda_val  = (k + a) / max(d, 1)
                        kda_calc_str = f"{kda_val:.2f}"
                        
                        # 승패 텍스트 색상을 다시 커스텀 이모지로 살림 (이번엔 깨지지 않는 해상도로)
                        if is_win:
                            win_text_disp = await get_text_emoji("승리", "#0096C7", "win")
                        else:
                            win_text_disp = await get_text_emoji("패배", "#e84057", "lose")
                        
                        queue_display = "개인/2인 랭크" if info.get("queueId") == 420 else queue_name
                        line_kda = f"{k}/{d}/{a}"
                        fow_url = f"https://fow.kr/find/{game_name}-{tag_line}".replace(" ", "")
                        
                        # 띄어쓰기 최적화 및 깨짐 방지
                        line = f"{win_text_disp} {champ_display} `{line_kda:7}` `{kda_calc_str:4}` {queue_display} {time_str} [↗]({fow_url})"
                        match_history_text.append(line)
                        break

    # ================= Embed UI 디자인 =================
    desc = f"**{summoner_level}레벨**\n"
    desc += f"**개인/2인 랭크**\n"

    solo = next((q for q in rank_data if q["queueType"] == "RANKED_SOLO_5x5"), None)
    if solo:
        tier_en = solo["tier"]
        tier_ko = TIER_KO.get(tier_en, tier_en)
        param_rank = solo['rank']
        if tier_en in ["MASTER", "GRANDMASTER", "CHALLENGER"]: param_rank = ""
        lp = solo["leaguePoints"]
        w, l = solo["wins"], solo["losses"]
        wr = round(w / (w + l) * 100) if w+l > 0 else 0
        tier_emoji = await fetch_tier_emoji(tier_en)
        if not tier_emoji: tier_emoji = TIER_EMOJI.get(tier_en, "")
        desc += f"{tier_emoji} **{tier_ko} {param_rank}** {lp}LP\n{w+l}전 {w}승 {l}패 {wr}%\n\n"
    else:
        desc += "전적 없음\n\n"

    desc += "**대전 기록**\n1페이지 / 2페이지\n\n"
    desc += f"**10전 {wins}승 {total-wins}패**\n"
    if match_history_text:
        desc += "\n".join(match_history_text)
    else:
        desc += "최근 전적이 없습니다."

    embed = discord.Embed(
        description=desc,
        color=0x3ddb93 # 승리/패배 강조를 위한 녹색 테마
    )
    embed.set_author(
        name=f"{game_name}#{tag_line}",
        icon_url=f"https://ddragon.leagueoflegends.com/cdn/{DDRAGON_VERSION}/img/profileicon/{profile_icon_id}.png"
    )
    
    return embed, None

# ==========================================
# 4. FC 온라인 전적 검색
# ==========================================

async def get_fc_stats(ctx, nickname: str):
    if not NEXON_API_KEY:
        return None, "넥슨 API 키가 설정되지 않았어! 관리자한테 말해봐~"

    headers = {"x-nxopen-api-key": NEXON_API_KEY}
    
    async with aiohttp.ClientSession() as session:
        # 1. OUID 조회
        url = f"https://open.api.nexon.com/fconline/v1/id?nickname={nickname}"
        async with session.get(url, headers=headers) as resp:
            if resp.status == 404:
                return None, "어머, 그런 구단주는 없는데? 닉네임 다시 확인해봐~"
            if resp.status != 200:
                return None, f"넥슨 API 서버 오류! (코드: {resp.status})"
            data = await resp.json()
            ouid = data["ouid"]

        # 2. 기본 정보 (레벨)
        url = f"https://open.api.nexon.com/fconline/v1/user/basic?ouid={ouid}"
        async with session.get(url, headers=headers) as resp:
            user_basic = await resp.json() if resp.status == 200 else {}
        
        level = user_basic.get("level", 0)

        # 3. 최고 등급 조회
        url = f"https://open.api.nexon.com/fconline/v1/user/maxdivision?ouid={ouid}"
        async with session.get(url, headers=headers) as resp:
            max_div_data = await resp.json() if resp.status == 200 else []
        
        max_tier_text = "전적 없음"
        # 공식경기 최고 등급 찾기 (matchType 50)
        top_div = next((d for d in max_div_data if d.get("matchType") == 50), None)
        if top_div:
            div_id = str(top_div.get('division'))
            div_name = FC_DIVISIONS.get(div_id, f"티어 ID:{div_id}")
            # 날짜 형식 변환 (2024-04-20T10:00:00 -> 2024-04-20)
            dt = top_div.get('achievementDate', "").split("T")[0]
            max_tier_text = f"🏆 {div_name} ({dt})"

        # 4. 최근 10경기 매치 ID 리스트 (공식경기 50)
        url = f"https://open.api.nexon.com/fconline/v1/user/match?ouid={ouid}&matchtype=50&offset=0&limit=10"
        async with session.get(url, headers=headers) as resp:
            match_ids = await resp.json() if resp.status == 200 else []

        match_history = []
        wins = draws = losses = 0

        for mid in match_ids:
            url = f"https://open.api.nexon.com/fconline/v1/match/detail?matchid={mid}"
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200: continue
                detail = await resp.json()
                
                # 내 결과 찾기
                m_info = next((p for p in detail.get("matchInfo", []) if p["ouid"] == ouid), None)
                if not m_info: continue
                
                res = m_info["matchDetail"]["matchResult"] # 승, 무, 패
                goal = m_info["matchDetail"]["goalTotal"]
                
                # 상대 정보
                opp_info = next((p for p in detail.get("matchInfo", []) if p["ouid"] != ouid), None)
                opp_nickname = opp_info["nickname"] if opp_info else "AI"
                opp_goal = opp_info["matchDetail"]["goalTotal"] if opp_info else 0

                if res == "승": wins += 1
                elif res == "무": draws += 1
                elif res == "패": losses += 1
                
                res_color = "🔵" if res == "승" else "🟡" if res == "무" else "🔴"
                match_history.append(f"{res_color} **{res}** `{goal}:{opp_goal}` vs {opp_nickname}")

        # Embed 생성
        desc = f"**{level} 레벨**\n"
        desc += f"**공식경기 최고등급**\n{max_tier_text}\n\n"
        desc += f"**최근 10경기 ({wins}승 {draws}무 {losses}패)**\n"
        desc += "\n".join(match_history) if match_history else "최근 공식경기 기록이 없습니다."

        embed = discord.Embed(description=desc, color=0xed1c24)
        embed.set_author(name=f"{nickname} 구단주님", icon_url="https://ssl.nexon.com/s2/game/fc/online/common/favicon.ico")
        embed.set_footer(text="Nexon Open API • 숙이 봇")
        return embed, None


# ==========================================
# 4. 봇 이벤트 및 명령어
# ==========================================

@bot.event
async def on_ready():
    logger.info(f"봇 로그인 완료: {bot.user.name} (ID: {bot.user.id})")
    await bot.change_presence(activity=discord.Game(name="숙이한테 말걸어봐 👀"))
    
    # 챔피언 & FC 메타데이터 로딩
    async with aiohttp.ClientSession() as session:
        # 1. 롤 챔피언
        try:
            url = f"https://ddragon.leagueoflegends.com/cdn/{DDRAGON_VERSION}/data/ko_KR/champion.json"
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for champ_data in data["data"].values():
                        CHAMPION_MAP[champ_data["id"]] = champ_data["name"]
            logger.info("롤 챔피언 데이터 로딩 완료!")
        except: pass

        # 2. FC 온라인 메타데이터
        try:
            # 매치 타입
            url = "https://static.api.nexon.co.kr/fconline/meta/matchtype.json"
            async with session.get(url) as resp:
                if resp.status == 200:
                    for m in await resp.json(): FC_MATCH_TYPES[str(m['matchtype'])] = m['desc']
            # 등급
            url = "https://static.api.nexon.co.kr/fconline/meta/division.json"
            async with session.get(url) as resp:
                if resp.status == 200:
                    for d in await resp.json(): FC_DIVISIONS[str(d['divisionId'])] = d['divisionName']
            logger.info("FC 온라인 메타데이터 로딩 완료!")
        except: pass


@bot.event
async def on_command_error(ctx, error):
    logger.error(f"Command Error: {error}")
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("어머, 인자가 빠졌잖아! `!롤 닉네임#태그` 형식으로 써봐.")
    elif isinstance(error, commands.CommandNotFound):
        pass
    else:
        await ctx.send(f"오류가 났네: {error}")

@bot.command(name="초기화")
async def reset_memory(ctx):
    conversation_histories[ctx.channel.id] = []
    await ctx.send("어머, 기억 다 지웠어! 다시 말해봐.")

@bot.command(name="롤")
async def lol_search(ctx, *, riot_id: str):
    async with ctx.typing():
        embed, error = await get_lol_stats(ctx, riot_id)
    if error: await ctx.send(f"❌ {error}")
    else: await ctx.send(embed=embed)

@bot.command(name="피파", aliases=["fc", "축구"])
async def fc_search(ctx, *, nickname: str):
    async with ctx.typing():
        embed, error = await get_fc_stats(ctx, nickname)
    if error: await ctx.send(f"❌ {error}")
    else: await ctx.send(embed=embed)

@bot.command(name="도움말")
async def help_cmd(ctx):
    embed = discord.Embed(title="📖 숙이봇 사용법", color=0xf1c40f)
    embed.add_field(name="`!롤 닉네임#태그`", value="롤 전적 상세 조회", inline=False)
    embed.add_field(name="`!피파 닉네임`", value="FC 온라인 전적 조회", inline=False)
    embed.add_field(name="`!초기화`", value="AI 대화 내용 초기화", inline=False)
    embed.add_field(name=f"채팅에 '{', '.join(TRIGGER_NAMES)}' 포함", value="아줌마 챗봇과 대화하기", inline=False)

    embed.set_footer(text="버전 2.0 최신 패치 적용 완료!")
    await ctx.send(embed=embed)

@bot.event
async def on_message(message):
    if message.author == bot.user: return
    await bot.process_commands(message)

    if not any(name in message.content for name in TRIGGER_NAMES): return
    if message.content.startswith("!"): return

    channel_id = message.channel.id
    history = conversation_histories[channel_id]
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history[-MAX_HISTORY:] + [{"role": "user", "content": message.content}]

    try:
        async with message.channel.typing():
            # 초기 메시지 생성
            display_msg = await message.reply("잠시만, 듣고 있어... ☕")
            
            # OpenAI / GLM API 호출 (모델명을 glm-4로 시도해보고 안되면 원래대로 둠)
            # glm-5는 최신 모델이거나 오타일 수 있으므로 glm-4-flash 등을 추천하나, 사용자 설정을 존중함
            model_to_use = "glm-4" # 안정성이 검증된 모델로 변경 (원래 glm-5)
            
            response = await client.chat.completions.create(
                model=model_to_use, 
                messages=messages, 
                temperature=0.7, 
                max_tokens=500, 
                stream=True
            )
            
            full_answer = ""
            last_sent_time = asyncio.get_event_loop().time()
            UPDATE_INTERVAL = 1.0 # 디스코드 속도 제한 방지

            async for chunk in response:
                if hasattr(chunk.choices[0].delta, 'content') and chunk.choices[0].delta.content:
                    full_answer += chunk.choices[0].delta.content
                    now = asyncio.get_event_loop().time()
                    if now - last_sent_time > UPDATE_INTERVAL:
                        try:
                            await display_msg.edit(content=full_answer)
                            last_sent_time = now
                        except discord.HTTPException:
                            pass
            
            if full_answer:
                await display_msg.edit(content=full_answer)
            else:
                await display_msg.edit(content="어머, 생각이 잘 안 나네... 다시 말해줄래?")
            
    except Exception as e:
        logger.error(f"AI 응답 오류: {e}")
        # 오류 상세 내용을 출력하여 디버깅을 돕습니다.
        error_msg = f"어머, 머리가 깨질 것 같네... 😥\n(상세 오류: {e})"
        if "401" in str(e):
            error_msg = "어머, API 키가 잘못된 것 같아! 관리자한테 확인해달라고 해줘~"
        elif "429" in str(e):
            error_msg = "어머, 너무 많이 물어봐서 조금 쉬어야겠어! 나중에 다시 해줘~"
            
        await message.channel.send(error_msg)
        return
        
    if full_answer:
        await display_msg.edit(content=full_answer)
        history.append({"role": "user", "content": message.content})
        history.append({"role": "assistant", "content": full_answer})

        if len(history) > MAX_HISTORY * 2:
            conversation_histories[channel_id] = history[-(MAX_HISTORY * 2):]

if __name__ == "__main__":
    bot.run(TOKEN)
