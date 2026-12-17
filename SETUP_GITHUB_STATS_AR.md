# تفعيل إحصائيات GitHub (بدون أي إعداد يدوي)

السكريبت دلوقتي بيستخدم `GITHUB_TOKEN` الجاهز في GitHub Actions تلقائيًا، فمش لازم تضيف أي Secret.

1. ارفع **محتويات** مجلد `github-profile` إلى جذر المستودع `ahmed4k4/ahmed4k4` (مع `.github/workflows` و`scripts` و`assets`).
2. من **Actions** افتح **Refresh profile statistics** واضغط **Run workflow** مرة واحدة.
3. بعدها بيتحدث تلقائيًا كل 6 ساعات، والموقع بيقرأ `assets/github-stats.json` منه.

اختياري (أدق): أضف Secret باسم `GH_STATS_TOKEN` (توكن قراءة عام). ولو ضفت `GITHUB_TOKEN` في متغيرات Vercel، الموقع هيجيب الأرقام مباشرة من GitHub لحظيًا.

لو GraphQL مش متاح، الـWorkflow مش بيفشل: بيستخدم بدائل (عدد الـIssues/PRs اللي علّقت عليها)، ومبيعرضش 0 كاذب.

## احتساب كومتات التحديث التلقائي في الـ Contributions
الـ Workflow بيعمل الكوميت بحيث الـ **Author** = حسابك و الـ **Committer** = `github-actions[bot]` (نفس شكل "ahmed4k4 authored and github-actions[bot] committed").
- الإيميل المستخدم: `ahmed4k4@yahoo.com` — لازم يكون **Verified** في GitHub → Settings → Emails.
- لو عايز إيميل تاني (مثلاً الـ noreply بتاع GitHub): Settings → Secrets and variables → Actions → **Variables** وضيف `CONTRIBUTOR_EMAIL` (و`CONTRIBUTOR_NAME` اختياري).
- الكومتات بتتحسب بس لو على الـ branch الافتراضي (`main`) والمستودع مش Fork.
- الكومتات القديمة الي اتعملت بالـ bot مش هتتحسب؛ الجديدة بس.
