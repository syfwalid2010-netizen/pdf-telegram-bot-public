# النشر على Railway

1. في Railway اختر **New Project** ثم **Deploy from GitHub repo** واختر هذا المستودع.
2. أضف Volume للخدمة واجعله mounted على `/data` حتى لا تضيع قاعدة البيانات وجلسة Telethon عند إعادة النشر.
3. من تبويب **Variables** أضف القيم التالية بنفسك ولا تضعها داخل الكود:

   - `API_ID`
   - `API_HASH`
   - `BOT_TOKEN`
   - `OWNER_ID`

4. المتغيرات الاختيارية موجودة في `.env.example`.
5. انشر الخدمة وراجع **Deploy Logs** حتى تظهر رسالة `bot is running`.

> لا تشغّل نسختين من البوت بنفس `BOT_TOKEN` في الوقت نفسه؛ أوقف النسخة القديمة أولاً عند نقل المشروع.
