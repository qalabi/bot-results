# طبقة التنفيذ على cTrader — مش موصولة بالمحرّك

`engine/ctrader_exec.py` بيبعت أوامر حقيقية للوسيط على حساب **ديمو** عن طريق cTrader Open API.
الملف **مش** مستورد في `engine.py`، و`MODE` سايب زي ما هو `"paper"`. مفيش حاجة بتشتغل لوحدها:
كل أمر بيتنادى من سطر الأوامر، أو من المحرّك بعد ما نوصّلهم بالطريقة اللي المستخدم يختارها.

الحمايات جوه الملف:
- بيرفض أي حساب `isLive = true` ومش بيكمّل (نفس قاعدة البوت: ديمو بس).
- الأزواج المسموحة بس `EURUSD` و`GBPUSD` و`USDJPY`، والمعادن مرفوضة من سطر الأوامر.
- وقف ١٠٠ نقطة افتراضي، مفيش هدف.
- مفيش توكنات ولا أسرار في الكود: كله من متغيرات البيئة.

## اللي بيتعمل مرة واحدة

1. **حساب ديمو cTrader** عند فيوجن ماركتس: من الـClient Hub (أو من تطبيق cTrader على التليفون)،
   حساب Zero ديمو. هيجي إيميل فيه بيانات الدخول، وأول دخول بيعمل cTrader ID (cTID).
2. **تطبيق Open API**: من بوابة Open API وانت داخل بالـcTID، اعمل تطبيق، وسجّل Redirect URI،
   وهتاخد `clientId` و`clientSecret`.
3. **موافقة مرة واحدة**:
   ```
   export CTRADER_CLIENT_ID=...
   export CTRADER_CLIENT_SECRET=...
   export CTRADER_REDIRECT_URI=https://...
   python engine/ctrader_exec.py --authorize-url
   ```
   افتح اللينك، اختار الحساب، اضغط Allow، وهترجع لصفحة فيها `?code=...` في العنوان.
4. **بدّل الكود بتوكنات** (التوكنات بتتكتب في ملف ٦٠٠، مش بتتطبع):
   ```
   python engine/ctrader_exec.py --exchange <CODE> --out tokens.json
   ```
   التوكن بيقعد ٣٠ يوم، والـrefresh token مش بينتهي، فالتجديد:
   ```
   python engine/ctrader_exec.py --refresh --out tokens.json
   ```
5. **حط المتغيرات** (`CTRADER_CLIENT_ID`, `CTRADER_CLIENT_SECRET`, `CTRADER_ACCESS_TOKEN`,
   `CTRADER_REFRESH_TOKEN`, `CTRADER_ACCOUNT_ID`) في أسرار الريبو أو في بيئة السيرفر. ممنوع في الملفات.
6. **اتأكد**: `python engine/ctrader_exec.py --selftest` — لازم يرجّع `"demo": true` ورقم الحساب والرصيد.
7. **أول أمر تجربة**: `python engine/ctrader_exec.py --order EURUSD buy --lots 0.01`
   ويرجّع `deal_id` و`position_id` و`stop_loss`. الدليل إن الأمر وصل الوسيط هو الـdeal id ده.

## قراءة الصفقة

- `--order` بيرجّع الـ`ProtoOAExecutionEvent`: رقم الصفقة (position_id)، رقم التنفيذ (deal_id)،
  سعر التنفيذ، والوقف اللي اتحدد على السيرفر.
- `--positions` بيقرأ `ProtoOAReconcile` وبيعرض المفتوح دلوقتي: الزوج، الاتجاه، اللوت، الدخول، والوقف.

## ملاحظات

- الاتصال بيتأكد لوحده: جرّبنا الاتصال بسيرفر الديمو بـ`clientId` غلط فرجع
  `CH_CLIENT_AUTH_FAILURE` — يعني المسار والمصادقة شغالين، وناقص بس بيانات حقيقية.
- الاتصال بيتعمل مرة لكل أمر (`reactor` واحد لكل عملية). لو المحرّك هيستخدمه كل ١٥ دقيقة،
  الأنسب اتصال دائم في عملية طويلة، والده تعديل على وش المحرّك مش على المنطق.
- السكربت محتاج `pip install ctrader-open-api`.
