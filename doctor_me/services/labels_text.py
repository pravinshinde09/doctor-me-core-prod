"""Fixed, reviewable user-facing texts (EN/HI) used by the backend.

SAFETY_MESSAGE reuses the wording of the app's former lib/utils/safety_message.dart.
Fallback templates are deliberately plain: observed facts, counts, lifestyle tips.
All texts here need the same clinical/language review as the red-flag rules.
"""
from doctor_me.services.labels import LABELS

SAFETY_MESSAGE = {
    "en": "This information is for general guidance only. It does not replace professional medical advice. "
          "If symptoms worsen or persist, seek medical help.",
    "hi": "यह जानकारी केवल सामान्य मार्गदर्शन के लिए है। यह पेशेवर चिकित्सा सलाह का विकल्प नहीं है। "
          "यदि लक्षण बढ़ें या बने रहें, तो चिकित्सा सहायता लें।",
}

TEMPLATES = {
    "en": {
        "summary_symptom": "You recorded {symptoms} today.",
        "summary_none": "No symptoms were recorded for today.",
        "obs_sleep": "You slept {hours} hours.",
        "obs_water": "You recorded {ml} ml of water.",
        "obs_exercise": "You recorded {minutes} minutes of activity.",
        "pattern": "{symptom} was recorded on {a} of {n} days with {trigger}.",
        "today_factor": "{trigger} was recorded today.",
        "gap": {
            "no_daily_report": "No daily report for today.",
            "no_meals_logged": "No meals logged today.",
            "no_water_logged": "No water logged today.",
            "no_activity_logged": "No activity logged today.",
            "no_symptom_check_in": "No symptom check-in today.",
        },
        "seek_care": "Please consider seeing a doctor, especially if the symptom is severe, worsening or lasting.",
    },
    "hi": {
        "summary_symptom": "आपने आज {symptoms} दर्ज किया।",
        "summary_none": "आज कोई लक्षण दर्ज नहीं हुआ।",
        "obs_sleep": "आप {hours} घंटे सोए।",
        "obs_water": "आपने {ml} ml पानी दर्ज किया।",
        "obs_exercise": "आपने {minutes} मिनट गतिविधि दर्ज की।",
        "pattern": "{trigger} वाले {n} में से {a} दिनों में {symptom} दर्ज हुआ।",
        "today_factor": "आज {trigger} दर्ज हुआ।",
        "gap": {
            "no_daily_report": "आज की दैनिक रिपोर्ट नहीं है।",
            "no_meals_logged": "आज कोई भोजन दर्ज नहीं हुआ।",
            "no_water_logged": "आज पानी दर्ज नहीं हुआ।",
            "no_activity_logged": "आज कोई गतिविधि दर्ज नहीं हुई।",
            "no_symptom_check_in": "आज लक्षण चेक-इन नहीं हुआ।",
        },
        "seek_care": "कृपया डॉक्टर से मिलने पर विचार करें, खासकर यदि लक्षण गंभीर हो, बढ़ रहा हो या बना रहे।",
    },
}

# Lifestyle tips per trigger: (category, en, hi). No medication, no dosing.
TIPS = {
    "low_hydration": ("hydration", "Drink water regularly through the day.", "दिन भर नियमित रूप से पानी पिएँ।"),
    "short_sleep": ("sleep", "Try to get enough sleep tonight.", "आज रात पर्याप्त नींद लेने की कोशिश करें।"),
    "poor_sleep_quality": ("sleep", "Keep a calm, regular bedtime routine.", "सोने का शांत और नियमित समय रखें।"),
    "frequent_sleep_interruptions": ("sleep", "Keep your bedroom quiet and dark.", "सोने का कमरा शांत और अँधेरा रखें।"),
    "high_screen_time": ("screen_time", "Take regular breaks from screens.", "स्क्रीन से नियमित ब्रेक लें।"),
    "screen_before_sleep": ("screen_time", "Avoid screens in the hour before bed.", "सोने से एक घंटा पहले स्क्रीन से बचें।"),
    "late_dinner": ("routine", "Try to eat dinner earlier in the evening.", "रात का भोजन शाम को जल्दी करने की कोशिश करें।"),
    "heavy_dinner": ("nutrition", "Choose a lighter dinner.", "हल्का रात का भोजन चुनें।"),
    "oily_food": ("nutrition", "Choose less oily or fried food.", "कम तैलीय या तला हुआ भोजन चुनें।"),
    "spicy_food": ("nutrition", "Choose milder food for a while.", "कुछ समय के लिए कम मसालेदार भोजन चुनें।"),
    "high_caffeine": ("nutrition", "Cut down on tea, coffee and cola.", "चाय, कॉफ़ी और कोला कम करें।"),
    "skipped_meal": ("nutrition", "Try not to skip meals.", "भोजन न छोड़ने की कोशिश करें।"),
    "no_outdoor_exposure": ("activity", "Spend some time outdoors in daylight.", "दिन के उजाले में कुछ समय बाहर बिताएँ।"),
    "no_exercise": ("activity", "Add some light activity, like a short walk.", "हल्की गतिविधि जोड़ें, जैसे थोड़ी सैर।"),
    "constipation": ("nutrition", "Include fibre-rich food and enough water.", "फाइबर युक्त भोजन और पर्याप्त पानी लें।"),
}


def label(key, locale):
    return LABELS.get(locale, LABELS["en"]).get(key, key.replace("_", " "))
