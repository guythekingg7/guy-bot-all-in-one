# GUY BOT

בוט דיסקורד רב־שרתים, מבוסס `discord.py`, שנוצר על ידי Guy. כולל קבלת פנים, פניות פרטיות, הגרלות, דרופים מהירים, תיקי עבודות, משוב, שליחת הודעות והסרת רקע מתמונות. הגדרות ונתונים נשמרים ב־SQLite. כפתורים נשארים פעילים אחרי הפעלה מחדש.

## דרישות

- Python 3.10 ומעלה (מומלץ Python 3.11)
- אפליקציית Discord Bot ומפתח Token
- הרשאות הבוט בשרת בהתאם לתכונות שמפעילים

## התקנה והפעלה

```bash
git clone https://github.com/guythekingg7/guy-bot-all-in-one.git
cd guy-bot-all-in-one
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
python -m pip install -r requirements.txt
cp .env.example .env
```

ערכו את `.env` והגדירו `DISCORD_TOKEN` למפתח של הבוט. לעולם אל תעלו את `.env` או את המפתח ל־GitHub. לאחר מכן הפעילו:

```bash
python bot.py
```

ב־GitHub Codespaces יש להוסיף את `DISCORD_TOKEN` כ־Codespaces Secret, ואז לפתוח טרמינל ולהפעיל את הפקודות להתקנה ולהרצה. אפשר לייצא אותו לסביבת הטרמינל כ־`export DISCORD_TOKEN="..."`; אין לשמור אותו בקובץ שנדחף ל־GitHub.

## הגדרת Discord Developer Portal

1. צרו אפליקציה ואת משתמש הבוט ב־Discord Developer Portal והעתיקו את ה־Token לסוד מקומי בלבד.
2. הפעילו **Server Members Intent** וגם **Message Content Intent** בעמוד Bot. נדרשים intents אלה להודעות קבלת פנים ולהסרת רקע.
3. הזמינו את הבוט לשרת עם `bot` ו־`applications.commands` scopes. העניקו לפי הצורך הרשאות View Channels, Send Messages, Embed Links, Attach Files, Read Message History, Manage Channels, Manage Roles. מקמו את תפקיד הבוט מעל התפקידים שהוא צריך להקצות.
4. פקודות Slash מסתנכרנות עם הפעלת הבוט. לאחר ההפעלה הראשונה ייתכן עיכוב עד שהפקודות יופיעו בכל השרתים.

## פקודות

כל שמות הפקודות באנגלית והתגובות למשתמשים בעברית.

- `/welcome setup` — ערוץ, תבנית הודעה אופציונלית (`{mention}`, `{user}`, `{server}`, `{count}`) ותפקיד אוטומטי; `/welcome test` לבדיקה.
- `/ticket setup` — ערוץ פאנל, תפקיד צוות וערוץ יומן אופציונלי; `/ticket panel` מפרסם את הפאנל שוב. `/ticket claim` ו־`/ticket close` וגם כפתורי הצוות עובדים בערוץ הפנייה.
- `/giveaway start` — פרס, משך (`30m`, `4h`, `2d`) ומספר זוכים; `/giveaway end`, `/giveaway cancel`, `/giveaway reroll` מקבלים מזהה הודעה אופציונלי, אחרת משתמשים בהגרלה הפעילה/האחרונה המתאימה.
- `/fast drop` — פרס שלוקח מי שלוחץ ראשון.
- `/portfolio setup` — ערוץ פאנל, ערוץ סקירה, תפקיד צוות וקטגוריה אופציונלית; `/portfolio panel`; `/portfolio apply` עם שלוש תמונות בדיוק. לצורך הפעלה, צוות מאשר או דוחה בערוץ הסקירה. האישור יוצר ערוץ תיק ציבורי בשם המבוסס על שם המשתמש.
- `/feedback setup` — ערוץ קבלת המשוב; `/feedback panel` מציג דירוג של 1–5 כוכבים וטופס טקסט. אפשר לבחור ערוץ אחר לפאנל.
- `/message send` — למנהלים בלבד; שולח הודעה או הטמעה עם כותרת, תיאור, צבע HEX ותחתית.
- `/background setup` — ערוץ ייעודי; תמונה חדשה בערוץ תעובד מקומית באמצעות `rembg` ו־Pillow ותוחזר כ־PNG שקוף.

פקודות setup וניהול מוגנות בהרשאות ניהול שרת/ערוצים לפי הצורך. מנגנון הפניות בודק תפקיד צוות. משתמשים מוגבלים לפנייה פתוחה אחת ולבקשת תיק עבודות אחת שממתינה לבדיקה.

## הערות הפעלה

- עיבוד `rembg` מוריד מודל ONNX בהרצה הראשונה וצורך CPU וזיכרון; זו ספריית קוד פתוח ולא API בתשלום. מומלץ להריץ ב־Codespace עם מספיק זיכרון.
- שמרו על אותו קובץ `guybot.sqlite3` בין הפעלות כדי לשמר הגדרות והגרלות. בצעו גיבוי תקופתי של הקובץ כשהבוט נעצר.
- לבוט דרושות הרשאות צפייה/שליחה בערוצים שהוגדרו. כדי להעניק תפקיד אוטומטי, תפקיד הבוט חייב להיות גבוה יותר מתפקיד היעד.
- פניות נסגרות עם תמליל `.txt` לערוץ היומן שהוגדר, ולאחר מכן הערוץ נמחק.
