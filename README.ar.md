<p align="center">
  <img src="docs/assets/bouloulou.png" alt="شعار بولولو: خروف بجرس ذهبي" width="180">
</p>

<h1 align="center">Bouloulou</h1>

<p align="center">
  سيرفر ماينكرافت، على طريقتك.<br>
  ثبّت. أدر. أتمت.
</p>

<p align="center">
  <a href="https://github.com/alaa-mekibes/bouloulou/releases"><img src="https://img.shields.io/github/v/release/alaa-mekibes/bouloulou?label=release" alt="آخر إصدار"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/alaa-mekibes/bouloulou" alt="رخصة MIT"></a>
  <a href="https://github.com/alaa-mekibes/bouloulou/stargazers"><img src="https://img.shields.io/github/stars/alaa-mekibes/bouloulou" alt="نجوم GitHub"></a>
</p>

<p align="center">Linux · Docker · Python · Bash · Telegram</p>

<p align="center">
  <a href="#التثبيت">التثبيت</a> · <a href="#المميزات">المميزات</a> · <a href="#التوثيق">التوثيق</a> · <a href="README.md">English</a>
</p>

بولولو قائمة تعمل في الطرفية لتثبيت سيرفر ماينكرافت وإدارته على خادم مبني على Ubuntu. يضيف بوت تيليجرام الاختياري إشعارات اللاعبين والإحصائيات والدردشة والنسخ الاحتياطي.

## التثبيت

تحتاج إلى خادم مبني على Ubuntu بصلاحيات root أو `sudo`، مع تثبيت `curl` و`git` و`python3`:

```bash
sudo apt update
sudo apt install -y curl git python3
```

راجع [سكريبت التثبيت](install.sh) قبل تشغيله بصلاحيات root. نفّذ على الخادم:

```bash
curl -fsSL https://raw.githubusercontent.com/alaa-mekibes/bouloulou/v1.3.0/install.sh | sudo bash
sudo bll
```

اختر **5 → 1** من القائمة لإعداد ماينكرافت. افتح المنفذ **TCP 25565** من لوحة مزود الخادم؛ يتصل اللاعبون عبر `YOUR_VPS_IP` (أو `YOUR_VPS_IP:25565`).

> إذا كان بولولو مثبّتًا، فلا تُعِد تشغيل سكريبت التثبيت للتحديث لأنه يستبدل `/root/bouloulou`. استخدم **الخيار 7** للتحديث أو الرجوع إلى إصدار سابق، واحتفظ بنسخة من الإعدادات قبل إعادة التثبيت.

## المميزات

- تثبيت Vanilla أو Fabric أو Forge أو NeoForge أو Paper، مع تحديد الإصدار والعالم والذاكرة.
- تشغيل السيرفر وإيقافه وإعادة تشغيله، وعرض السجلات وإرسال الأوامر من قائمة `bll`.
- بوت تيليجرام اختياري لأحداث اللعبة والدردشة وإحصائيات اللاعبين وأوامر المشرفين.
- نسخ احتياطية مجدولة أو عند الطلب، مع رفعها إلى تيليجرام وإمكانية استعادة العالم.

## التوثيق

| المهمة | من أين تبدأ |
| --- | --- |
| إدارة السيرفر | نفّذ `sudo bll`؛ استخدم **الخيار 1** للتشغيل والسجلات و**الخيار 2** لإرسال الأوامر. |
| إعداد بوت تيليجرام | استخدم **الخيار 4**. ستحتاج إلى رمز البوت من BotFather ومعرّف القناة، ويمكنك إضافة معرّف مجموعة اختياري. لا يمكن طلب النسخ الاحتياطي أو إلغاؤه عبر تيليجرام إلا من القناة المحددة مباشرةً أو من مشرف مجموعة يتأكد البوت من صلاحياته؛ وقد يحتاج البوت لصلاحيات مشرف في المجموعة للتحقق. |
| استبعاد اللاعبين الوهميين | استخدم **الخيار 8** لعرض قواعد الأسماء الكاملة والبادئات واللواحق والتعابير النمطية أو إضافتها وحذفها. تُحمّل التغييرات تلقائيًا. |
| النسخ الاحتياطي والاستعادة | استخدم **الخيار 3**. يتطلب النسخ بيانات البوت و`7z` (`p7zip-full`)؛ إعداد البوت يضيف نسخًا يوميًا الساعة 07:00. |
| التحديث أو الرجوع | استخدم **الخيار 7** لاختيار إصدار. راجع [ملاحظات v1.3.0](docs/releases/v1.3.0.md) أو [الإصدارات](https://github.com/alaa-mekibes/bouloulou/releases). |
| تغيير لغة البوت | اختر العربية أو الإنجليزية عند إعداد البوت؛ القوالب في [`language/`](language/). |

**قبل الاستعادة:** تُحذف بيانات `/root/minecraft` ويحل محلها محتوى النسخة المختارة. احتفظ بنسخة مستقلة من العالم المهم. وضع الحسابات غير الأصلية (offline/cracked) يعطّل التحقق من حسابات ماينكرافت، فلا تستخدمه إلا إذا فهمت المخاطر. لا تشارك ملف `.telegram.env` أو رمز بوت تيليجرام.

يعمل ماينكرافت داخل Docker في `/root/minecraft`، وتوجد ملفات بولولو وإعدادات البوت في `/root/bouloulou`. المشروع متاح بموجب [رخصة MIT](LICENSE)، وهو نسخة مشتقة من [wissam-al-kahwaji/shammat](https://github.com/wissam-al-kahwaji/shammat).
