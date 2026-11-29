# University AI Knowledge Hub — Telegram бот + сайт

## 29.11.2026 (кеш) — пернетақта 4 бөлімге жинақталды

- Хабарлама жолының астында 8 батырманың орнына **4 бөлім**: 👤 Менің оқуым · 🏫 Кампус · 📋 Процестер · 🔔 Ескертулер.
- Бөлімді басқанда бот онда не істей алатынын, **ботқа қалай жазуға болатынын (мысал сұрақтар)** және ең жиі керек әрекеттердің батырмаларын көрсетеді. Студент жазуды үйренеді, бот AI болып қалады; асыққан студент батырманы басады.
- **Алғаш `/start`** басқан студенттен бірден тіл сұралады: [🇰🇿 Қазақша] [🇷🇺 Русский] [🇬🇧 English]. Сәлемдесу мен пернетақта таңдалған тілде шығады; бұл бір-ақ рет сұралады. Кейін `/lang` арқылы немесе басқа тілде жазып ауыстыруға болады.
- Жаңа функция тиісті бөлімге қосылады (`telegram_bot.SECTION_BUTTONS`, мәтіндері `locales/*.json` → `sections`), пернетақта өспейді. Ескі пернетақтаның батырмалары да жұмыс істей береді.

## 29.11.2026 — университет хабарландырулары (US16)

- **AI өзі жауап береді:** «не жаңалық?» деп сұрағанда бот соңғы 2–4 жаңалықты күнімен өз сөзімен айтып береді, астында сілтемелері, сүзгілері мен ескертулері бар карточка шығады. Instagram дереккөз ретінде алынып тасталды.

- **Командасыз:** «Жаңалықтар қандай?» деп жазу жеткілікті (AI ассистент), немесе пернетақта мен негізгі мәзірдегі «📰 Жаңалықтар», сайттың «Кампус» беті. `/news` тек жасырын қосымша жол ретінде қалды (мәзірде де, `/help`-те де жоқ). Бот sdu.edu.kz жаңалықтарын студенттің тілінде және ресми Telegram арналарының (t.me/sdu_university, t.me/sdu_media — токенсіз, ашық беті арқылы) посттарын көрсетеді: күні, дереккөзі, тақырыбы, сілтемесі.
- **Тақырып сүзгісі:** Оқу, Іс-шаралар, Қабылдау, Шәкіртақы, Мансап, Халықаралық, Ғылым, Спорт, Жалпы; дереккөз бойынша да сүзуге болады.
- **Жазылу:** «🔔 Ескертулер» батырмасы (немесе `/notify` → «📰 Хабарландырулар»). Тақырыптарды таңдауға болады (ештеңе таңдалмаса — бәрі). Тек жазылғаннан кейін шыққан посттар бір реттен келеді; сабақ/дедлайн ескертулерімен бір тексеру арқылы жұмыс істейді (Vercel-де Redis + 5 минуттық cron).

## 23.11.2026 (кеш) — ескертулер Vercel-де, нұсқаулық үш тілде

- **Ескертулер Vercel-де жұмыс істемейтін.** Vercel-де тұрақты процесс жоқ: минут сайын тексеретін таймер ол жерде мүлде қосылмайтын, ал боттың жадысы (`/tmp`) әр cold start сайын өшетін. Сондықтан `/notify` «Қосулы» дегенімен, ескерту тек қосқан сәтте ғана келетін. Енді:
  - Redis (Upstash) қосылса, әр студенттің баптауы, байланысқан аккаунттары мен тілі Redis-те **шифрланып** сақталады (`bot_store.py`) — cold start-тан кейін де ұмытылмайды.
  - `.github/workflows/reminders.yml` әр 5 минут сайын `POST /api/cron/reminders` шақырады; ол Redis-тегі жазылушыларды тексеріп, ескертуді жібереді. Әр ескерту Redis-те алдын ала «брондалады», сондықтан екі тексеру қатар жүрсе де қайталанбайды.
  - Redis әлі жоқ болса немесе тексеру соңғы 20 минутта жүрмесе, `/notify` карточкасы «ескертулер уақытша тоқтатылған» деп ашық жазады — «Қосулы» батырмасы бос уәде бермейді.
- **Іске қосу (бір рет):** Vercel → Storage → Create Database → **Upstash for Redis** (тегін жоспар) → Connect Project (`KV_REST_API_URL`, `KV_REST_API_TOKEN` өздігінен қосылады) → Redeploy. Тексеру: `https://sdu-hub-bot.vercel.app/api/health` ішінде `"bot_state": "redis"`. Қосымша қауіпсіздік: бірдей кездейсоқ `CRON_SECRET` мәнін Vercel env-ге және GitHub → Settings → Secrets and variables → Actions-қа қосыңыз. Сол Redis сайттағы «Connect MySDU» (SDU Platform OAuth) үшін де жарайды.
- **Сайттағы «Нұсқаулық» енді үш тілде:** `knowledge/registration_guide.kk.md` және `.ru.md` қосылды (бұрын тек ағылшынша файл болған). Портал батырмалары мен хабарламалары порталдағыдай ағылшынша қалды. Ағылшынша нұсқа өзгерсе, аудармаларды да жаңартыңыз. Аудармалар AI промптына қайталанып қосылмайды. Telegram-дағы толық нұсқаулық файлы да студенттің тілінде.
- **Аудит түзетулері:** сайт күнтізбесіндегі Moodle «орындалды» белгісі қате ID-мен (`instance`) тексерілетін — енді әрекеттің `view.php?id=<cmid>` сілтемесінен алынады; айлық күнтізбе семестр біткеннен кейін (`data/schedule_meta.json`, 12.12.2026) сабақ көрсетпейді; Word-тағы нұсқаулыққа редактор түсініктемесі түспейді; `vercel.json`-да барлық модуль бар екенін тест тексереді.

## 23.11.2026 — соңғы өзгерістер

- **SDU Life ивенттері** бот пен сайтқа ортақ қосылды: ашық беттегі нақты күн, уақыт, орын, сипаттама және постер. Кэш — 5 минут; уақытша ақауда соңғы дерек 1 сағатқа дейін «ескірген» белгісімен көрсетіледі. Ботта ескі `campus_events.md` резерві сақталған.
- **US14:** Moodle дедлайнына 12 сағат қалғанда Telegram ескертуі. **US15:** MySDU-дағы жеке сабаққа 15 минут қалғанда пән мен аудитория. Баптау: **Аккаунт → Ескертулер** немесе `/notify`. Жеке сабақ кестесі: **Аккаунт → Менің кестем** немесе `/schedule`. Секцияны қолмен таңдау қажет емес.
- **Apple стиліне жақын сайт:** жаңа басты бет, ассистент, тірі ивенттер, жеке апталық кесте, нұсқаулық; үш тіл және телефонға бейімделген. «Менің аптам» енді MySDU-дағы жеке сабақтар мен Moodle дедлайндарын аккаунтқа кіргеннен кейін автоматты жүктейді. Іздеу, секцияны қолмен қосу және браузерде жеке кесте құрастыру алынды.
- **Ескертулерге тұрақты процесс қажет** (кешкі жаңарту: енді Vercel-де Redis + әр 5 минуттық тексеру арқылы да жұмыс істейді, жоғарыны қараңыз). Тұрақты хостта бір ғана `python bot.py` процесін немесе тұрақты webhook хостын іске қосып, `bot_state.pickle` файлын тұрақты дискіде сақтаңыз. Жаңа тәуелділікті `pip install -r requirements.txt` арқылы орнатыңыз.

User story талаптары және іске қосу: [docs/USER_STORIES.md](docs/USER_STORIES.md). Сайттағы жеке кесте: [docs/PERSONAL_WEEK.md](docs/PERSONAL_WEEK.md).

Бір білім қоры, бір промпт, екі интерфейс:

```
core.py            ← білім қоры, промпт, қателер, тілдер; Gemini немесе DeepSeek
assistant.py       ← бірыңғай AI ассистент: модель бот қызметтерін tool ретінде шақырады
├── telegram_bot.py  Telegram боты; кез келген мәтін → assistant_bot.py
│   └── bot.py       polling режимінде іске қосу  →  python bot.py
└── main.py          сайт + REST API (+ webhook)  →  uvicorn main:app --reload
```

Бот пен сайт бір `core.py`-ды қолданады, сондықтан екеуі әрқашан **бірдей
құжаттардан бірдей жауап** береді. Жаңа мүмкіндікті бір жерге қоссаң,
екеуінде де жұмыс істейді.

---

## 1. Орнату

```bash
pip install -r requirements.txt
cp env.example .env        # Windows: copy env.example .env
```

`.env` файлын ашып толтыр:

| Айнымалы | Қайдан аласың |
|---|---|
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey |
| `GEMINI_MODEL` | мысалы `gemini-flash-latest` |
| `TELEGRAM_BOT_TOKEN` | Telegram-дағы **@BotFather** → `/newbot` |

> ⚠️ Бұрынғы кілтің чатқа жүктелген `.env` файлында ашық тұрды — AI Studio-да
> оны өшіріп, жаңасын жасап ал.

Жобаны git-ке қоссаң, түбірде `.gitignore` файлын жаса:

```gitignore
.env
bot_state.pickle
__pycache__/
*.pyc
```

`.env` бір рет коммитке түссе, кейін өшірсең де git тарихында қалады —
сондықтан алдымен `.gitignore`.

## 1.5. Тексеру

```bash
python selftest.py
```

Кітапханалар, `.env`, `knowledge/`, нұсқаулық, Gemini жауабының уақыты және
бот токені — бәрі бір команда мен тексеріледі. Демо алдында осыны қос.

## 2. Білім қорын толтыру

`knowledge/` папкасына университеттің бекітілген құжаттарын сал (`.md`,
`.txt`, `.docx`). Толық нұсқаулық — `knowledge/README.md`.

Файлдар өзгергенде автоматты түрде қайта оқылады — серверді қайта қосудың
қажеті жоқ.

Қазір қорда тұрған SDU материалдары (бәрі sdu.edu.kz ашық беттерінен және
my.sdu.edu.kz-тегі ашық Student Handbook пен ережелер PDF-інен, 18.10.2026
тексерілген; әр файлдың басында дереккөз сілтемелері бар):

| Файл | Не бар |
| :---- | :---- |
| `sdu_academic_calendar_2026_2027.md` | Күз/көктем/жаз күндері: withdrawal, сессия, FX, тіркелу, мерекелер |
| `sdu_academic_rules.md` | Бағалау шкаласы, 70% қатысу, ECTS, Add/Drop, FX/F/AW, жазғы семестр, GPA, стипендия, үздік диплом, академ демалыс |
| `sdu_student_services.md` | Анықтамалар, студенттік ID карта, түлек құжаттары, төлем жолдары, IT көмек, барлық email-дер |
| `sdu_campus_life.md` | Student House бағасы мен құжаттары, медпункт пен анықтама ережесі, психолог, клубтар, карьера, инклюзия, халықаралық студенттер |

Оқу ақысының сомасы қорда жоқ: сайтта ол тек PDF-те, бот бағаны ойдан
айтпай, Tuition fees бетіне немесе accounting@sdu.edu.kz-ке жібереді.
my.sdu.edu.kz ішкі беттері логинмен ашылады, сондықтан олардан тек
`registration_guide.md` бар.

## 3. Ботты іске қосу

```bash
python bot.py
```

Терминалда `connected as @sening_botyn` деп шықса — дайын. Telegram-нан ботты
тауып `/start` бас.

**Командалар**

User story нөмірлері — Excel-дегі `main` парағының `#story` бағаны.

Командаларды теру міндетті емес: «Бағаларымды көрсет» немесе «Ертең 14-тен
16-ға дейін бос аудитория бар ма?» деп жазсаңыз жеткілікті (3.1-бөлім).

Telegram-дағы «/» мәзірінде 5 команда тұрады: `/start` (негізгі мәзір
батырмалары), `/account` (порталға кіру, Moodle-ді байланыстыру, екеуінің
байланысын өшіру), `/notify` (ескертулер), `/lang` және `/help` («🆕 Жаңа чат» батырмасымен, ол
`/reset`-тің орнына). Қабылдау комиссиясына (`DOCUMENTS_REVIEWER_IDS`) мәзірде
`/review` те шығады. Төмендегі басқа командалар мәзірде көрсетілмейді, бірақ
терсе бұрынғыдай жұмыс істейді. Қалған функциялар үшін: ол AI
ассистенттің жаңа құралы (tool) болады, керек болса `/start`-қа батырма қосылады.

Жеке чатта хабарлама жолының астында тұрақты батырмалар бар (`/start`-пен
келеді): 👤 Аккаунт, 📆 Күнтізбе, 🚪 Бос аудиториялар, 🎉 Ивенттер,
🍽 Асхана, 📚 Расписание құру, 📄 Құжаттар. 📊 Бағалар мен 📅 Дедлайндар
👤 Аккаунт ішіндегі батырмалар. «📆 Күнтізбе» AI арқылы семестрдің негізгі
мерзімдерін студенттің тілінде айтады, «🍽 Асхана» бағалар тізімін
(`knowledge/sdu_canteen_menu.md`) көрсетеді. Қалған батырма AI-сыз тікелей
функцияны ашады. Студент басқа тілде жаза бастаса (кемі 3 сөз), бот
батырмаларды, мәзірді және карталарды сол тілге ауыстырады.
Расписание нұсқаулығы енді қысқаша (3 тілде) шығады, ал толық нұсқасын
«📄 Толық нұсқаулық» батырмасы Word файлы етіп жібереді. Ивенттер тізімінде
күні өткен ивенттер көрсетілмейді (күндерді таңдаса, бәрі шығады).

| Команда | Не істейді | User story |
|---|---|---|
| — (жай мәтін) | Сұраққа білім қорынан жауап береді | US1 |
| `/guide` | Расписание құру нұсқаулығы + портал батырмасы | US2 |
| `/rooms` (`/room`) | Бос кабинеттер; `/rooms 14:30`, `/rooms 20.10 14:00-16:00`, күн/уақыт батырмалары | US3 |
| `/events` | Кампус ивенттері күні бойынша; `/events 01.11-30.11`, ℹ️ толық мәлімет | US4 |
| `/grade` | Порталдағы бағалар мен транскрипт | US5 |
| `/lang` | Қазақша / Русский / English | US6 |
| `/account` | Екі аккаунт бір жерде: кіру, Moodle-ді байланыстыру, байланысын өшіру | US7 |
| `/login` | Университет ID-і мен паролі арқылы кіру, сосын негізгі мәзір | US7 |
| `/deadline` (`/deadlines`) | Moodle дедлайндары, аккаунтты байланыстыру | — |
| `/documents` | Оқуға қабылдау құжаттарын тапсыру, мәртебесін көру | US8 |
| `/review` | Тапсырылған құжаттарды тексеру (тек қабылдау комиссиясы) | US8 |
| `/notify` (`/notifications`) | Ескертулерді қосу/өшіру батырмалары бар хабарламаны ашады | US14–US15 |
| `/unlink` | Портал байланысын өшіру | — |
| `/unlink_moodle` | Moodle байланысын өшіру | — |
| `/cancel` | Аккаунтқа кіруді тоқтату | — |
| `/reset` | Әңгіме тарихын тазартады | — |
| `/help` | Анықтама | — |

Тіл мен әңгіме тарихы әр қолданушыға бөлек сақталады (`bot_state.pickle`),
сондықтан ботты қайта қосқанда да жоғалмайды.

## 3.1. Бірыңғай AI ассистент

Ботқа командасыз, жай сөзбен, үш тілдің кез келгенінде жазуға болады:

| Студент жазады | Не болады |
|---|---|
| «What deadlines do I have?» | `get_my_deadlines` → Moodle дедлайндары (`/deadline` картасы) + қысқа жауап |
| «Бағаларымды көрсет», «GPA-м қанша?» | `get_my_grades` → порталдағы транскрипт (`/grade` картасы) |
| «Дискреткадан бағам қандай?», «Сколько я получил по физике?» | `get_my_grades(course=…)` → **тек сол пәннің** бағасы, «📊 Барлық бағалар» батырмасымен |
| «Ертең 14-тен 16-ға дейін бос аудитория бар ма?» | `find_free_rooms` → модель күн мен уақытты өзі есептейді (`/rooms` картасы) |
| «Какие мероприятия на кампусе?» | `get_campus_events` → SDU Life; резерв — білім қоры |
| «How do I register for courses?» | `get_registration_guide` (портал батырмасымен) немесе білім қоры |
| «Уиздроул қашан бітеді?», «Когда add/drop?», «Финалдар қашан?» | академиялық күнтізбе: порталға кірген болса `get_academic_calendar` → порталдың System Calendar картасы, кірмесе білім қорынан (sdu.edu.kz). Кіруді сұрамайды, Moodle-ге жібермейді |
| «What documents do I need to submit?» | `get_required_documents` → ресми тізім (кірген болса — өз тізімі), «📄 Құжат тапсыру» |
| жатақхана, оқу ақысы, стипендия, ID карта, анықтама | білім қорынан жауап + **ресми дереккөз сілтемесі** |
| «Log me in to Moodle» | `sign_in` → қауіпсіз кіру батырмасы |

`assistant.py` модельге (Gemini немесе DeepSeek, function calling) tool-дардың
сипаттамасын береді, модель керегін таңдайды. `assistant_bot.py` оны бар
функциялардың өз кодымен орындайды (grade, moodle, rooms, events, documents —
ойдан шығарылған дерек жоқ) және команданың картасын батырмаларымен көрсетеді.
Модель тізімді қайталамай, сұраққа 1–2 сөйлеммен жауап береді. Картада не
көрсетілгені тарихқа қысқаша жазылады, сондықтан «ал ең жақыны қайсы?» сияқты
келесі сұрақтарға жауап бере алады.

Кейде модель функцияны шақырудың орнына оны мәтін ретінде жазып жібереді,
мысалы `<result name="get_my_grades">…</result>`. Мұндай мәтін студентке
көрсетілмейді. Бот оны танып, функцияны өзі орындайды да, картасын көрсетеді
(`assistant.written_calls`). Бұл жағдай production-да шын болған.

**Бір пәннің бағасы.** Модель пәннің лақап атын немесе басқа тілдегі атын
транскриптегі ресми атқа айналдырады («дискретка» → Discrete Mathematics,
«матан» → Calculus, «история Казахстана» → History of Kazakhstan).
`grade.match_courses` пәнді коды (MAT 156, mat156) немесе атауының сөздері
бойынша барлық семестрден табады. Сандар дәл салыстырылады, рим сандары да
сан болып саналады: «Calculus 2» = «Calculus II», бірақ ол Calculus I емес.
Пән қайта тапсырылған болса, әр әрекеті көрсетіледі. Табылмаса, соңғы семестр
көрсетіледі және модель пәннің табылмағанын айтады.

**Кіру және автоматты жалғасу.** Аккаунт байланыспаса, жеке дерек (бағалар,
дедлайндар) сұралғанда бот «🔐 Кіру» / «✖️ Қазір емес» ұсынады. Сұрақ 15 минут
сақталады. Батырма бар кіру диалогын ашады (студент нөмірі → пароль → код,
немесе Moodle логині → пароль). Пароль хабарламасы бірден өшіріледі және
AI-ға **ешқашан** түспейді; AI чатта пароль сұрамайды. Кіргеннен кейін бот
сақталған сұрақты өзі қайта орындап жауап береді, студент сұрағын қайталамайды.
Жеке деректер тек жеке чатта көрсетіледі. `/grade` командасы да енді кіргеннен
кейін бағаларды бірден көрсетеді (бұрын «байланыстырылды» деумен тоқтайтын).

**Уақыт.** Әр модель сұрауы `RESPONSE_BUDGET_SECONDS` ішінде (US1: 5 с) болуы
керек, әйтпесе «Connection error». Tool қолданылса, модель екі рет шақырылады,
ал портал мен Moodle-ден дерек жүктеу олардың өз timeout-тарымен шектеледі.

Сайттағы чат енді ортақ AI құралдарын қолданады: тірі ивенттер, асхана, нұсқаулық, бос аудиториялар және құжаттар тізімі. `/api/me/chat` тек осы браузерде байланыстырылған аккаунттың сабақтарын, бағаларын және Moodle дедлайндарын сұраққа қажет болғанда оқиды. AI-ға пароль, код, cookie немесе токен берілмейді. Аккаунттан шыққанда чат тарихы тазарады. `/api/chat` жеке аккаунттарды оқымайды.

## 4. Сайтты іске қосу

```bash
uvicorn main:app --reload
```

→ http://127.0.0.1:8000

| Endpoint | Не қайтарады |
|---|---|
| `GET /` | `static/index.html` |
| `POST /api/chat` | `{message, history, lang}` → `{reply}` |
| `GET /api/guide?lang=kk` | нұсқаулық мәтіні |
| `GET /api/health` | сервер тірі ме, қандай құжаттар көрінеді |
| `GET /api/events` | SDU Life ашық ивенттері, `source`, `fetched_at`, `stale` |
| `GET /api/schedule?course=CSS217` | пән секциялары, сабақ уақыты және аудитория; беттеу үшін `offset` |
| `GET /api/config` | Telegram ботының ашық сілтемесі және уақыт белдеуі |
| `GET /api/me/week?week=2026-11-23` | сайтта байланыстырылған MySDU сабақтары мен Moodle дедлайндары |
| `POST /api/me/mysdu/login`, `/api/me/mysdu/code` | MySDU-ға кіру және пошта кодын растау |
| `POST /api/me/moodle/login` | Moodle-ді сайтқа байланыстыру |
| `POST /api/me/disconnect` | сайттағы аккаунт байланысын өшіру |

`/api/health` — демо алдында тексеруге ыңғайлы: `documents` тізімі бос болса,
`knowledge/` папкасы бос деген сөз.

Бот пен сайтты **бір уақытта** қосуға болады — екі бөлек терминал:

```bash
python bot.py                    # 1-терминал
uvicorn main:app --reload        # 2-терминал
```

## 5. Webhook режимі (серверге шыққанда)

Ноутбукте polling жеткілікті. Хостингке (Railway, Render, VPS) қойғанда бір
ғана процесс сайтты да, ботты да ұстай алады:

```ini
TELEGRAM_MODE=webhook
TELEGRAM_WEBHOOK_URL=https://sening-domenin.up.railway.app
TELEGRAM_WEBHOOK_SECRET=кездейсоқ_ұзын_жол
```

Сосын тек `uvicorn main:app --host 0.0.0.0 --port $PORT` қосасың — `bot.py`
керек емес. Webhook-ты Telegram-ға тіркеу автоматты түрде жүреді.

`TELEGRAM_WEBHOOK_SECRET` — Telegram әр сұраныста қайтаратын құпия жол;
онсыз webhook-қа кез келген адам жалған хабар жібере алады.

## 5.1. Vercel-ге деплой

Vercel — serverless: тұрақты процесс жоқ, әр сұраныс жеке, қысқа өмір
сүретін функцияда өңделеді. Сондықтан:

- **`python bot.py` (polling) Vercel-де мүлде істемейді.** Тек
  `TELEGRAM_MODE=webhook` арқылы жұмыс істейді.
- **`bot_state.pickle` тұрақты сақталмайды.** Vercel-дің файл жүйесі
  тек `/tmp`-ке жазуға рұқсат етеді, ол да cold start сайын өшіп кетеді.
  Шешімі — Redis: Vercel → Storage → **Upstash for Redis** → Connect Project
  → Redeploy. Сонда `bot_store.py` әр студенттің `user_data`-сын Redis-те
  шифрлап сақтайды (тіл, тарих, аккаунттар, ескерту баптаулары), ал
  `/api/cron/reminders` ескертулерді жібереді (төмендегі «Ескертулер
  Vercel-де»). Redis жоқ кезде бот бұрынғыдай жадымен жұмыс істейді.
- **Webhook-ты бір рет қолмен тіркеу керек.** ASGI `lifespan` startup
  оқиғасы Vercel-де әр cold start сайын шақырыла бермейді, сондықтан
  автоматты тіркеуге сенбе:

  ```bash
  python scripts/register_webhook.py https://your-app.vercel.app
  ```

  Деплой URL-ы өзгерген сайын осыны қайта қос.

**Қадамдар:**

1. Vercel жоба баптауларында (Project → Settings → Environment Variables)
   мыналарды қос: `GEMINI_API_KEY`, `GEMINI_MODEL`, `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_MODE=webhook`, `TELEGRAM_WEBHOOK_URL` (өз Vercel домениің),
   `TELEGRAM_WEBHOOK_SECRET`, қажет болса `REGISTRATION_PORTAL_URL`.
2. Vercel-ге push жаса (`vercel.json` + `api/index.py` осы репода бар,
   Vercel оларды автоматты таниды).
3. Деплой аяқталғаннан кейін `python scripts/register_webhook.py
   https://<деплой-домені>` қос.
4. `https://<деплой-домені>/api/health` ашып, сервер тірі екенін тексер.

---

## User story-лерге сәйкестік

Тексерулер: `tests/test_user_stories.py` (US1–US7 QA сценарийлері),
`tests/test_documents.py` (US8, AI құжат тексеруі), `tests/test_i18n.py` (US6),
`tests/test_assistant.py` (бірыңғай ассистент, кіргеннен кейін жалғасу),
`tests/test_calendar.py` (US13, порталдың System Calendar беті).

### US1 — AI чатбот (QA: US5QATest)

| Талап | Қайда орындалған |
|---|---|
| Еркін мәтінмен сұрақ | `telegram_bot.on_question`, `POST /api/chat` |
| Тек бекітілген білім қоры (RAG) | `core.SYSTEM_PROMPT` + `core.load_knowledge()` |
| Жауап табылмаса — fallback | Модель дәл осы сөйлеммен жауап береді: «I don't have this information, please contact the administration» (сұрақтың тілінде) |
| «Connection error» ескертуі | Сервер қолжетімсіз болса **немесе 5 секундта жауап болмаса**, бот күтуді тоқтатып, «Connection error» көрсетеді |
| 5 секунд ішінде жауап | `RESPONSE_BUDGET_SECONDS=5` — қатаң шек; `SLOW_RESPONSE_SECONDS` — әр жауап уақыты терминалда жазылады |

Терминалдағы лог тест есебіне тікелей қоюға жарайды:

```
[core] answered in 2.3s (target 5s)
[core] no answer within 5s - stopped waiting (US1: Connection error)
```

Модель 5 секундқа үлгермесе, `.env`-те `RESPONSE_BUDGET_SECONDS`-ты көбейтуге
болады — бірақ сонда US1 талабы орындалмайды.

### US2 — Расписание құру нұсқаулығы (QA: US3QATest)

`/guide` командасы `knowledge/registration_guide.<lang>.md` файлын көрсетеді
(кестелер, сілтемелер Telegram-да да, сайтта да дұрыс шығады). Қазір
`registration_guide.kk.md` (қазақша), `registration_guide.ru.md` (орысша) және
`registration_guide.md` (ағылшынша, түпнұсқа) бар; тілге сай файл болмаса,
ағылшынша нұсқа көрсетіледі. Аудармалар AI білім қорына қосылмайды (AI
сол фактілерді түпнұсқадан алады).

- Файл жоқ болса — «Guide not available for this semester…», **басқа
  семестрдің нұсқаулығын көрсетпейді**.
- Файл бар, бірақ оқылмаса — «Registration guide is temporarily unavailable.
  Please try again.» және 🔄 Retry батырмасы (сайтта да).
- Портал батырмасы әрдайым бар: әдепкі `https://my.sdu.edu.kz/`,
  `.env`-тегі `REGISTRATION_PORTAL_URL` оны ауыстырады.

### US3 — Бос кабинеттер (QA: US1QATest)

`/rooms 20.10 14:00-16:00` — сол күні **бүкіл аралықта** бос кабинеттер
(сабақ дәл басталу уақытында аяқталса немесе дәл аяқталу уақытында басталса,
қиылыс емес). Нәтиже ғимарат бойынша топталады, «Available according to
schedule» деп белгіленеді және кесте дерегінің күні көрсетіледі
(`data/schedule_meta.json` — кестені ауыстырғанда осы күнді де жаңартыңыз).
Қате сұрау, бос кабинет жоқ және дерек жүктелмеуі — үш бөлек хабарлама;
соңғысында Retry таңдалған күн мен уақытты сақтайды.

### US4 — Кампус ивенттері (QA: US2QATest)

`/events` — SDU Life ашық ивенттері күні мен уақыты бойынша (кірусіз); дереккөз істемесе, төмендегі файл резерві қолданылады; `/events 01.11-30.11`
— тек сол аралықта басталатындары. ℹ️ батырмасы толық мәліметті ашады.
Ұйымдастырушы `knowledge/campus_events.md` ішінде `- Status: Cancelled /
Postponed / Draft` және `- New date: …` жаза алады: draft көрсетілмейді,
шегерілген ивентте жаңа күні не «New date to be confirmed» шығады. Уақыты не
орны жарияланбаса — «To be confirmed». Дерек оқылмаса — Retry.

### US5 — Бағалар мен транскрипт (QA: US4QATest)

Жарияланбаған баға (бос немесе «IP») — «Not published», ешқашан 0 емес.
Бот транскрипт бетін (`index.php?mod=transkript`) оқиды, ал онда тек қорытынды
бағалар бар. Сондықтан жүріп жатқан пәннің аттестация (midterm) балдары әзірге
көрінбейді. Оларды қосу үшін порталдағы Grades бетінің құрылымы керек.
Портал жауап бермесе — «Academic records are temporarily unavailable…» және
Retry (кэшті емес, порталды қайта сұрайды). Жазба жоқ болса — «No academic
records available».

### US6 — Үш тіл (QA: US6QATest)

Интерфейстің барлық мәтіні — `locales/kk.json`, `locales/ru.json`,
`locales/en.json` (бот та, сайт та). Мәтінді өзгерту үшін тек JSON-ды
түзетесіз; `tests/test_i18n.py` үш файлдың кілттері мен `{placeholder}`-лері
бірдей екенін тексереді.
Бірінші рет `/start` басқанда бот ағылшынша ашылады, Telegram баптауындағы
тілге тәуелсіз. `/lang` арқылы таңдалған тіл сақталады; жеке чаттағы командалар
мәзірі де таңдалған тілге ауысады. Gemini студент қай тілде жазса, сол тілде жауап береді —
құжаттар басқа тілде болса да.

### US7 — Жүйеге кіру (QA: US7QATest)

- `/login` — университет ID-і (студент нөмірі) мен портал паролі, қажет болса
  поштаға келген код; сәтті болса, жеке негізгі мәзір ашылады. Пароль тек
  my.sdu.edu.kz-ке жіберіледі, хабарлама бірден өшіріледі, ешқайда сақталмайды.
- Қате пароль — «❌ Invalid credentials…» және қалған әрекет саны. Бот сол
  жерде паролді қайта күтеді: студент оны **командасыз** қайта жазады, бұл
  әрекеттер біткенше жалғасады. Студент нөмірі қате болса — «🔢 Студент нөмірін
  өзгерту» батырмасы (Moodle-де «👤 Логинді өзгерту»). Бір аккаунтқа
  қатарынан 5 қате — 15 минутқа «Account temporarily locked»: бұл уақытта
  пароль сұралмайды, порталға сұрау жіберілмейді (Moodle кіруі де солай).
  Баптаулар: `LOGIN_MAX_FAILURES`, `LOGIN_LOCK_MINUTES` (`env.example`).
- Кіру сәтсіз аяқталса (бұғатталды, портал жауап бермеді), келесі 3 минутта
  пароль сияқты хабарлама (бос орынсыз бір сөз, ішінде цифр не таңба бар) AI-ға
  жіберілмейді. Бот оны өшіріп, «🔒 Бұл пароль сияқты…» деп жауап береді
  (`login_guard.maybe_secret`).
- Әр кіру уақыты 3 секундтық мақсатпен терминалда жазылады:
  `[auth] portal password check: 1.4s (target 3s)`.

### Әлі деректі қажет ететіндер

Бұларды кодпен ойдан шығаруға болмайды — университеттен дерек керек:
басқа семестрлердің нұсқаулығы және оның қазақша/орысша нұсқасы (US2);
кабинеттердің қабаты, сыйымдылығы, броньдары мен жабылуы (US3); алдағы
ивенттер — қазіргі бес ивенттің бәрі өтіп кеткен (US4); сайтта кіру беті жоқ
(US7, бот арқылы ғана).

### US8 — Құжат тапсыру (Document Submission)

`/documents` немесе мәзірдегі «📄 Құжаттар» батырмасы жаңа студентке оқуға қабылдау
құжаттарын бот арқылы тапсыруға мүмкіндік береді. Тек жеке чатта жұмыс істейді.

| Талап | Қайда орындалған |
|---|---|
| Алғышарт: белсенді аккаунт | Құжаттар портал аккаунтына (студент нөміріне) тіркеледі. Портал байланыспаған болса, `/documents` алдымен ортақ портал кіруін ұсынады (`accounts_bot`), кірген соң тізім өзі ашылады |
| Міндетті құжаттар тізімі | `data/required_documents.json` — SDU ресми бетінен: [sdu.edu.kz/en/admission-3-2](https://sdu.edu.kz/en/admission-3-2/). Грант (9 міндетті) және ақылы оқу (9 міндетті) бөлек; «қажет болса» құжаттары тапсыруды бұғаттамайды |
| Формат дұрыс болмаса ескерту | `documents.check_file()`: PDF, JPG, PNG (фото 3×4 — тек JPG/PNG), ең көбі 10 МБ; кеңейтім мен MIME түрі сәйкес болуы керек. Қате файл сақталмайды |
| Құжаттың **түрін** тексеру (AI) | `doc_check.py`: формат тексерісінен өткен файлды Gemini vision қарап, түрін атайды; бот оны сұралған құжатпен салыстырады. Басқа құжат (мысалы UNT орнына сабақ кестесі, паспорт, студенттік билет) — «бұл … сияқты», сақталмайды; бұлыңғыр/қараңғы файл — «анығырақ жіберіңіз», сақталмайды. Модельге қай құжат сұралғаны айтылмайды, сондықтан ол күтілген жауапқа бейімделмейді |
| Құжат жетіспесе ескерту және бұғаттау | `DocumentStore.submit()` → «Please upload the missing document: …», мәртебе өзгермейді (QA сценарийі 2) |
| «Submission successful» | Барлық міндетті құжат жүктелгенде «📤 Тапсыру» (QA сценарийі 1) |
| Мәртебе нақты уақытта | Әр жүктеуден кейін тізім жаңа мәртебемен қайта шығады; қабылдау комиссиясы ✅/❌ басқан сәтте студентке хабарлама келеді, бәрі қабылданса — «🎉 … аяқталды» |
| Мәртебе айнымалылары | Файл: `uploaded → under_review → verified / rejected` (жаңасы жүктелсе — `replaced`); өтінім: `draft`, `under_review`, `needs_correction`, `verified` |
| Тапсырылған құжаттар кестесі (БД) | SQLite: `submissions`, `submitted_documents` (`data/documents.db`, git-ке түспейді). Әр жүктеу жаңа жол — тарихы сақталады |
| DMS stored procedures | `DocumentStore` әдістері (`start`, `save`, `submit`, `review`, `get`, `pending_reviews`) — әрқайсысы бір транзакция, бір процедураға сәйкес. Университеттің нақты DMS-і қосылғанда тек осы класс ауысады |

**AI тексеруі және дербес деректер.** Модельден тек құжаттың *түрі* сұралады.
Оның жауабы JSON схемасымен шектелген: түрдің атауы (enum), `readable`
(иә/жоқ) және сенімділік (enum). Есім, ЖСН (ИИН), паспорт нөмірі, туған күн
немесе файлдағы басқа мәтін қайтатын өріс жоқ. Файл тек жадта, тек осы
тексеріс үшін ұсталады; дискіге жазылмайды, логқа тек түр атаулары түседі.
Модельдер кезекпен сұралады: `GEMINI_MODEL`, сосын `GEMINI_FALLBACK_MODEL`, ең
соңында `gemini-flash-lite-latest`. Минуттық лимиттен асқан модель (429) немесе
жоқ модель (404) қайта сұралмайды, бірден келесісіне өтеді. Бәрі қолжетімсіз
болса, файл **өздігінен сақталмайды**. Студент екі батырманың бірін таңдайды:
«🔄 Қайта тексеру» немесе «📤 Тексерусіз жіберу». Екіншісін таңдаса, файл
сақталады және оны комиссия қолмен тексереді, сондықтан құжат тапсыру
бұғатталмайды. Бұрынғы нұсқа файлды бірден сақтап қоятын: тексеру
істемегенде ағаштардың суреті «Photo 3×4 cm» ретінде қабылданып кеткен.
`DOCUMENT_CHECK=off` тексерісті өшіреді. DeepSeek суретті қабылдамайды,
сондықтан тексеріс `GEMINI_API_KEY`-ді қажет етеді.

**Қабылдау комиссиясы.** `.env` ішінде `DOCUMENTS_REVIEWER_IDS=123456789,987654321`
(Telegram user ID, үтірмен; әрқайсысы ботқа бір рет `/start` басуы керек). Тапсырылған
әр файл оларға «✅ Қабылдау / ❌ Қабылдамау» батырмаларымен келеді; қабылдамаса,
себебін таңдайды (оқылмайды / басқа құжат / толық емес не мерзімі өткен). `/review` —
тексеруді күтіп тұрған файлдарды қайта жібереді. Тізім бос болса, құжаттар
«тексерілуде» күйінде қала береді (Deferred сценарийі).

**Бұл — оқу прототипі.** Бот алғашқы экранда да, әр тізімнің астында да
құжаттар SDU-ға ресми түрде жіберілмейтінін, ресми тапсыру admissions.sdu.edu.kz
және Қабылдау комиссиясы арқылы жүретінін айтады. Демода шын құжаттарды
(әсіресе 075, флюорография сияқты медициналық анықтамаларды) емес, тест
файлдарын жүктеңіз. Шын студенттерге іске қосу үшін алдымен университетпен
(Қабылдау комиссиясы, IT бөлімі) келісу және дербес деректерді қорғау керек.

**Шектеулер.** Файлдың өзі Telegram серверінде қалады, базада тек `file_id` пен
сипаттамасы сақталады; сондықтан бот токенін ауыстырсаңыз, ескі файлдар ашылмайды.
Университеттің DMS-і мен admissions.sdu.edu.kz-ке қосылу әлі жоқ — олардың API-ы
берілгенде `DocumentStore` соларға жалғанады. Vercel-де база `/tmp`-те, cold start
кезінде өшеді; тұрақты хостинг керек. Құжаттар тізімі өзгерсе, тек JSON файлын
жаңартыңыз (`checked` күнін де).

### US11 (Excel №11) — Асхана мәзірі мен бағалары

`knowledge/sdu_canteen_menu.md`: асхананың екі сөресі, барлығы 110 позиция,
қазақша/орысша/ағылшынша атауымен:
- **Асхана сөресі** (48): комбо, шаурма, тоқаш-бәліш, тәттілер, сусындар,
  қосымша (трубочка, стаканчик, вилка);
- **Belka Food** (62): пицца, пиде, донер, бургер, хот-дог, тост,
  тіскебасар, комбо, сусындар (әр көлемі бөлек жол).
Бағалар баға жазулары мен мәзір экрандарының суретінен алынды
(19.11.2026), бірнешеуін команда берді. «🍽 Асхана» батырмасы әр сөрені
бөлек хабарламамен көрсетеді, ал AI «Шаурма қанша?» сияқты сұраққа сол
кестеден жауап береді. Тізімде жоқ тағамның бағасын бот ойдан
шығармайды. Сөре қосу: `## Place: English | Қазақша | Русский`, бөлім
қосу: `### English | Қазақша | Русский`, тағам қосу: кестеге бір жол
(`canteen.py` оқиды; ағылшынша атау бүкіл файлда бірегей болуы керек).

Бірнеше тағамның жалпы бағасын («2 шаурма мен айран қанша?») AI өзі
қоспайды: ол тек тағамдар мен санын анықтап, `canteen_order_total` құралын
шақырады, ал соманы `canteen.order_total()` кестеден дәл есептейді. Бот
«🧾 тапсырыс» картасын көрсетеді (әр тағам, саны, бағасы, барлығы); тізімде
жоқ немесе түсініксіз атау («шаурма» — тауық па, сиыр ма?) есепке
кірмей, бөлек жазылады.

### US13 — Академиялық күнтізбе (QA: US13QATest)

Команда жоқ, студент жай сұрайды: «Уиздроул қашан бітеді?», «Когда add/drop?»,
«Финалдар қашан?». Бұрын модель мұндай сұрақты Moodle дедлайндарымен шатастырып,
Moodle-ге кіруді сұрайтын. Енді жауаптың екі дереккөзі бар:

- **Порталға кірмеген студент.** Жауап `knowledge/sdu_academic_calendar_2026_2027.md`
  файлынан алынады (ресми https://sdu.edu.kz/en/academic-calendar/). Бір
  сұраудың өзі жеткілікті, кіру керек емес.
- **Порталға кірген студент.** `get_academic_calendar` порталдың
  **Information → System Calendar** бетін (`index.php?mod=calendar`) оқып,
  картаны көрсетеді. Картада әр терезенің нақты басталу және аяқталу уақыты
  тұрады: 🟢 қазір ашық, 🔜 әлі ашылған жоқ, ⚪ аяқталды. Студенттің жеке
  рұқсаттары да (мысалы, өзінің тіркелу уақыты) осында шығады.

Бет мәліметтерді AJAX арқылы жүктейді (`academic_calendar.py`):
`POST index.php` (`ajx=1&mod=calendar&action=GetCalendar&yt=20261`, сосын
`GetPermissions`). Жауабы `{"CODE":"1","DATA":"<table>…"}` түрінде келеді.
Семестр коды `<select id="ysem">` ішінде: 20261 = 2026–2027 Fall, 20252 =
Spring, 20253 = Summer. Сессия біткенде портал JSON орнына `#!…` белгісін
қайтарады. Бот ондайда ескі сессияны ұмытып, жауапты білім қорынан береді.

Порталдағы терезелердің көбі 00:00-де жабылады. Мысалы, «Late withdrawal
19.10.2026 00:00 – 12.12.2026 00:00» болса, уиздроулдың соңғы күні — 11
желтоқсан. Модель «12-сінде бітеді» деп қателеспеуі үшін оған жабылу уақыты
емес, `until` (соңғы күн немесе уақыт) беріледі. Порталдағы «Final Exam»
терезесі (14.12–05.01) емтихан кезеңінен ұзағырақ. Сондықтан емтихан күндері
білім қорынан алынады (14–26.12.2026).

## Біріктірілген бот

Барлық команда бір `TELEGRAM_BOT_TOKEN` және бір `build_application()` арқылы
жұмыс істейді. Іске қосу: `python bot.py`; webhook режимінде `main.py` сол
ботты қолданады. Қосымша бот процесін іске қосудың қажеті жоқ.

- `/deadline`: Moodle аккаунтына жеке чатта кіру, дедлайндарды мерзімі бойынша
  көрсету. Пароль сақталмайды; сессия ғана сақталады. `/unlink_moodle` оны өшіреді.
- `/events`: алдымен SDU Life ашық ивенттері; ол қолжетімсіз болса `knowledge/campus_events.md` ішіндегі жарияланған ивенттер.
  Мәртебесі кампус күнтізбесі бойынша есептеледі. Конференцияның өтініш дедлайны
  мен ивенттің күні бөлек көрсетіледі. Мәлімет түпнұсқаның тілінде, мәртебе мен
  интерфейс `/lang` тілінде. Бұл команда Gemini сұрауын жібермейді.
- `/rooms` немесе `/room`: `data/schedule.json` кестесі бойынша бос кабинеттер.
  `/rooms 14:30` және күн/сабақ уақыты батырмалары бар. Бұл тек сабақ кестесінің
  есебі: нақты броньдар мен аудиторияның физикалық қолжетімділігі кірмейді.
  Жаңа семестрде кесте файлын жаңарту керек.
- `/grade` пен `/deadline` ортақ кіру диалогын қолданады. Бірінен екіншісіне
  ауысқанда алдыңғы кіру тоқтайды. `/events`, `/rooms`, `/help` сияқты басқа
  командалар да кіруді аяқтап, өз әрекетін орындайды. `/cancel` — тоқтату.

Тексеру (нақты аккаунт пен API кілтінсіз, сыртқы сервистерге сұраусыз):

```bash
python -m unittest discover -s tests -v
```

Commit/branch дереккөздері мен өзгерістер: [INTEGRATION.md](INTEGRATION.md).

## Қолайлы негізгі мәзір

`/start` оқу, кампус, оқуға қабылдау және баптаулар бөлімдерін көрсетеді. Оның
астындағы жеті батырма дедлайндарды, бағаларды, ивенттерді, бос кабинеттерді,
кесте құру нұсқаулығын, құжат тапсыруды және тіл таңдауды ашады (екі бағанмен,
тіл — соңғы жолда). Команданы қолмен теру міндетті емес.
`/help` ішінде әңгіме тарихын тазарту, кіруді тоқтату және аккаунттарды ажырату
командалары жеке бөлімге жинақталған. Тілді ауыстырғанда негізгі мәзір де сол
тілде қайта көрсетіледі. Бағалар мен Moodle кіруі тек жеке чатта орындалады.


### Automatic personal timetable reminders

A linked MySDU account now supplies the student's own Course Schedule for
15-minute class reminders and the **My timetable** card. There is no manual campus-section selection in the bot.
The student explicitly enables class/deadline reminders with `/notify`.
MySDU and Moodle connect buttons appear if the corresponding account is missing;
signing in returns to the reminder settings. Website and Telegram account sessions
remain separate. Enabling a reminder immediately checks for events already inside
the 15-minute/12-hour window. The minute job continues checking afterwards on a
persistent host, sharing duplicate suppression with the immediate check. Toggle and timetable buttons edit the existing Telegram card
and acknowledge the callback silently.

Delivery requires the existing continuously running scheduler. On Railway,
Render or a VPS, run `python bot.py` with `REMINDERS_ENABLED=on` and
`BOT_STATE_PATH` pointing to a durable mounted volume. Install `requirements.txt`
and configure `TELEGRAM_BOT_TOKEN` and the AI environment variables as above.
If moving from a Vercel webhook to polling, remove the old Telegram webhook
before starting the polling worker; only one worker may consume updates.
Alternatively, use the existing persistent FastAPI webhook mode. The Vercel
website may remain deployed independently with `TELEGRAM_MODE=off`.

### Ескертулер Vercel-де (reminders on Vercel)

Vercel functions cannot keep the minute scheduler running, and their `/tmp`
state does not survive. A cron against that ephemeral state could miss or
repeat reminders, so on Vercel delivery needs durable state:

1. **Redis.** Vercel → Storage → Create Database → Upstash for Redis → Connect
   Project, then Redeploy. `KV_REST_API_URL`/`KV_REST_API_TOKEN` are set by the
   integration (`BOT_STATE_REDIS_*`, `UPSTASH_REDIS_REST_*` and
   `SDU_OAUTH_REDIS_*` are accepted too). `/api/health` then shows
   `"bot_state": "redis"`.
2. **The webhook** (`bot_store.synced`) loads the student's `user_data` from
   Redis before each update and saves it after a change, Fernet-encrypted with
   `WEB_SESSION_SECRET` (or a key derived from `TELEGRAM_BOT_TOKEN`). If Redis
   cannot be read, the update runs from memory and nothing is written back.
   Students with a reminder switched on are kept in a Redis set.
3. **The check.** `.github/workflows/reminders.yml` POSTs
   `/api/cron/reminders` every 5 minutes (GitHub may start it a few minutes
   late; any other scheduler, e.g. cron-job.org every minute, works too).
   `notifications.durable_tick` reads the subscribed records, works on copies,
   and merges back only its own results for the same session. Every message is
   first claimed with `SET NX` in Redis, so overlapping checks, the "enable"
   click and other instances never send it twice; an undelivered message
   releases its claim and is retried. A second call within 50 seconds does
   nothing. With `CRON_SECRET` set (same value as the GitHub Actions secret)
   only `Authorization: Bearer <CRON_SECRET>` is accepted. The answer holds
   counts only.
4. **Honest status.** Without Redis, or when no check has finished in the last
   20 minutes, `/notify` adds "Automatic reminders are currently paused…", and
   the assistant is told delivery is paused. A button showing On is a
   preference, not proof of a running scheduler.


### Assistant service access

The shared assistant can query full SDU Life event facts (including descriptions,
organizers, source links and named past events), real timetable rows, the canteen
menu, connection status and the complete approved registration guide. Tool results
are verified sources alongside the knowledge base. Website chat uses the same
service clients through `/api/me/chat`, with encrypted account cookies scoped to
that visitor and same-origin checks. `/api/chat` remains public-data-only.
Missing accounts open the existing secure sign-in dialog; account secrets never
reach the model. No private data is returned from another user's session.

### Full-month calendar and SDU Platform sign-in

The website now displays the entire selected month, with previous/current/next
month navigation and a mobile-friendly day detail panel. Moodle events are read
from its monthly calendar rather than the incomplete action-events feed.
Completed activities stay visible. Completion is confirmed using Moodle's
completion records; a past due date is never treated as completed, and unavailable
completion tracking is labelled unknown. Sources fail independently: a MySDU
outage remains an explicit error while Moodle data can still be displayed.

The website's Connect MySDU button now uses SDU Platform OAuth/PKCE; the provider
handles any required 2FA. See [docs/SDU_OAUTH.md](docs/SDU_OAUTH.md) for the exact
registered callback/client ID, Vercel Redis requirements and the tested errors.
The OAuth client currently requests only profile and schedule reads. The existing
Telegram sign-in/client remains separate. Live OAuth sign-in was not verified.

### MySDU verification before linking

Native Telegram sign-in and the legacy website password endpoints now follow
same-origin HTTP, meta-refresh and literal JavaScript redirects to MySDU's
verification form. The observed `verification.php` form (a `code` input without
an explicit type) is supported. Passwords and verification codes are posted,
never put in URLs. A menu, session cookie or HTTP 200 is insufficient for success:
the client must open and recognize the protected transcript after verification.
If MySDU legitimately reuses a verified session, no new code is forced.

Unknown/maintenance pages raise an availability error instead of empty grades
or successful linking. A challenge on a previously saved session is reported
explicitly and the student can sign in again; timetable reminders never use it
as an empty schedule. Offline tests cover both Telegram and website responses.
The university's browser sign-in and 2FA were observed successfully; the updated
Telegram flow has not been tested with live student credentials.
