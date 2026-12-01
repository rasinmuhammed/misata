"""Grammars for text that belongs to one kind of table.

A course catalogue, a streaming library, a hotel and a social feed each have
their own way of writing. Course titles name a skill at a level, show titles
follow their genre, hotel names and stay reviews talk about rooms, staff and
location, and comments react to a post the way people do. Each grammar here
uses the inline ``((a|b))`` and ``[[optional]]`` sugar of
:class:`misata.microtext.Grammar` and reads the row it is written for where
the row says something: a course's category and level, a show's type and
genre, a hotel's city, a review's rating and title.

The rendering functions take the generator's RNG, so output is reproducible
for a seed.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from misata.microtext import Grammar, MicrotextGenerator, Rule
from misata.paraphrase import vary_keeping

# ---------------------------------------------------------------------------
# Course titles
# ---------------------------------------------------------------------------

#: Per category: the skills a course teaches, the tools it uses, and what a
#: learner comes away able to do.
_COURSE_SUBJECTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]] = {
    "programming": (
        ("Python", "JavaScript", "TypeScript", "Go", "Rust", "Java", "C#", "Kotlin", "Swift",
         "SQL", "Web Development", "REST APIs", "Algorithms and Data Structures", "Git and GitHub",
         "Object-Oriented Programming", "Unit Testing", "Docker", "Linux Command Line"),
        ("React", "Django", "Flask", "Node.js", "Spring Boot", "PostgreSQL", "AWS", "VS Code",
         "FastAPI", "Kubernetes"),
        ("Build Your First Web App", "Write Clean, Testable Code", "Ship a Production API",
         "Automate the Boring Stuff", "Pass the Technical Interview", "Build a CLI Tool",
         "Deploy to the Cloud", "Design Scalable Backends"),
    ),
    "data_science": (
        ("Data Analysis", "Machine Learning", "Statistics", "Deep Learning", "Data Visualization",
         "Time Series Forecasting", "Natural Language Processing", "A/B Testing", "Feature Engineering",
         "Bayesian Statistics", "Computer Vision", "Data Cleaning", "Recommender Systems",
         "Causal Inference"),
        ("Python", "pandas", "scikit-learn", "PyTorch", "R", "SQL", "Tableau", "Jupyter",
         "TensorFlow", "Power BI"),
        ("Turn Raw Data into Decisions", "Build Models That Ship", "Tell Stories with Data",
         "Forecast with Confidence", "Run Experiments That Matter", "Land a Data Job",
         "Answer Business Questions with Data", "Build an End-to-End Project"),
    ),
    "design": (
        ("UX Design", "UI Design", "Graphic Design", "Typography", "Logo Design", "Figma",
         "Design Systems", "Interaction Design", "Color Theory", "Illustration", "Motion Design",
         "Web Design", "User Research", "Brand Identity"),
        ("Figma", "Adobe Illustrator", "Photoshop", "After Effects", "Procreate", "Sketch",
         "InDesign", "Framer"),
        ("Design Interfaces People Love", "Build a Portfolio That Gets Interviews",
         "Create a Brand from Scratch", "Prototype in a Weekend", "Run Usability Tests",
         "Design for Accessibility", "Master Layout and Grids"),
    ),
    "business": (
        ("Project Management", "Leadership", "Business Strategy", "Negotiation", "Public Speaking",
         "Entrepreneurship", "Product Management", "Operations Management", "Agile and Scrum",
         "Business Writing", "Team Management", "Startup Fundraising", "Change Management",
         "Excel for Business"),
        ("Excel", "Notion", "Jira", "Trello", "PowerPoint", "Google Sheets", "Asana", "Miro"),
        ("Lead Teams with Confidence", "Run Projects on Time and on Budget",
         "Pitch Your Idea to Investors", "Make Better Decisions", "Get Promoted to Manager",
         "Launch a Side Business", "Negotiate Your Salary", "Write Proposals That Win"),
    ),
    "marketing": (
        ("Digital Marketing", "SEO", "Content Marketing", "Social Media Marketing", "Email Marketing",
         "Copywriting", "Google Ads", "Marketing Analytics", "Growth Marketing", "Brand Strategy",
         "Influencer Marketing", "Facebook Ads", "Affiliate Marketing", "Product Marketing"),
        ("Google Analytics", "HubSpot", "Mailchimp", "Canva", "Meta Ads Manager", "Semrush",
         "Google Tag Manager", "Ahrefs"),
        ("Grow an Audience from Zero", "Write Copy That Converts", "Rank on Page One",
         "Build a Content Engine", "Run Profitable Ad Campaigns", "Measure What Matters",
         "Launch a Product Online"),
    ),
    "photography": (
        ("Photography", "Portrait Photography", "Landscape Photography", "Street Photography",
         "Lightroom Editing", "Product Photography", "Food Photography", "Night Photography",
         "Wedding Photography", "Studio Lighting", "Smartphone Photography", "Composition",
         "Wildlife Photography", "Black and White Photography"),
        ("Lightroom", "Photoshop", "Capture One", "a Mirrorless Camera", "Natural Light",
         "Off-Camera Flash", "Your iPhone"),
        ("Take Photos You're Proud Of", "Shoot in Manual Mode", "Edit Like a Pro",
         "Start a Photography Business", "Master Light and Shadow", "Build a Portfolio"),
    ),
    "music": (
        ("Guitar", "Piano", "Music Theory", "Songwriting", "Music Production", "Singing",
         "Mixing and Mastering", "Ukulele", "Drums", "Bass Guitar", "Ear Training",
         "Jazz Improvisation", "Beat Making", "Sight Reading"),
        ("Ableton Live", "Logic Pro", "FL Studio", "Pro Tools", "GarageBand", "a MIDI Keyboard"),
        ("Play Your First Songs", "Write and Record a Track", "Sing with Confidence",
         "Read Music Fluently", "Finish Your First EP", "Play by Ear"),
    ),
    "language": (
        ("Spanish", "French", "German", "Japanese", "Mandarin Chinese", "Italian", "Korean",
         "Portuguese", "Arabic", "English Grammar", "Business English", "IELTS Preparation",
         "Conversational Spanish", "Russian"),
        ("Everyday Conversations", "Short Stories", "Podcasts", "Flashcards", "Role Play"),
        ("Hold Your First Conversation", "Travel with Confidence", "Reach B1 Fluency",
         "Pass Your Exam", "Speak Like a Local", "Read Your First Novel"),
    ),
    "finance": (
        ("Personal Finance", "Investing", "Financial Modeling", "Accounting", "Stock Market Investing",
         "Corporate Finance", "Budgeting", "Valuation", "Options Trading", "Retirement Planning",
         "Financial Analysis", "Real Estate Investing", "Bookkeeping", "Tax Basics"),
        ("Excel", "Google Sheets", "QuickBooks", "Bloomberg", "Python", "Xero"),
        ("Take Control of Your Money", "Build a Three-Statement Model", "Invest for the Long Term",
         "Read a Balance Sheet", "Value a Company", "Retire Early"),
    ),
    "health": (
        ("Nutrition", "Yoga", "Mindfulness", "Strength Training", "Meditation", "Sleep Science",
         "Running", "Mobility and Stretching", "Pilates", "Stress Management", "First Aid",
         "Healthy Cooking", "Weight Training", "Breathwork"),
        ("Bodyweight Exercises", "Kettlebells", "a Resistance Band", "Simple Recipes",
         "Daily Habits", "Guided Practice"),
        ("Build Habits That Last", "Run Your First 10K", "Sleep Better Tonight",
         "Get Strong at Home", "Eat Well on a Budget", "Find Calm in Ten Minutes a Day"),
    ),
}

_COURSE_LEVELS = ("beginner", "intermediate", "advanced", "all_levels")

_COURSE_RULES: Dict[str, List[Rule]] = {
    "beginner": [
        (3, "{topic} for ((Beginners|Absolute Beginners|Complete Beginners))"),
        (3, "Introduction to {topic}"),
        (2, "{topic} Fundamentals"),
        (2, "Getting Started with {topic}"),
        (2, "{topic} from Scratch[[: {outcome}]]"),
        (2, "Learn {topic}: {outcome}"),
        (1, "{topic} Basics[[ with {tool}]]"),
        (1, "{topic} 101"),
        (1, "Your First Steps in {topic}"),
    ],
    "intermediate": [
        (3, "Practical {topic}[[: {outcome}]]"),
        (2, "{topic} in Practice: {outcome}"),
        (3, "Hands-On {topic} with {tool}"),
        (2, "{topic} with {tool}"),
        (2, "Applied {topic}"),
        (2, "{topic}: {outcome}"),
        (1, "Beyond the Basics: {topic}"),
        (1, "Intermediate {topic}[[ with {tool}]]"),
        (1, "{topic} Projects: {outcome}"),
    ],
    "advanced": [
        (3, "Advanced {topic}[[ with {tool}]]"),
        (2, "Mastering {topic}"),
        (2, "{topic} Masterclass"),
        (2, "Expert {topic}: {outcome}"),
        (1, "{topic} ((at Scale|in Production|Deep Dive))"),
        (1, "Professional {topic}: {outcome}"),
    ],
    "all_levels": [
        (3, "The Complete {topic} ((Course|Bootcamp|Guide))[[ {year}]]"),
        (2, "{topic} Bootcamp: {outcome}"),
        (2, "{topic}: Zero to ((Hero|Pro|Confident))"),
        (1, "The {topic} Handbook"),
        (1, "{topic} A-Z"),
        (2, "{topic} in ((4|6|8|10|12)) Weeks"),
        (2, "{topic}: {outcome}"),
        (1, "Everything You Need to Know About {topic}"),
    ],
}


def course_titles(rng: np.random.Generator, size: int,
                  categories: Optional[Sequence] = None,
                  levels: Optional[Sequence] = None) -> List[str]:
    """Course titles that teach the row's category at the row's level."""
    g = Grammar(_COURSE_RULES, rng)
    keys = list(_COURSE_SUBJECTS)
    out: List[str] = []
    for i in range(size):
        category = _row_value(categories, i)
        if category not in _COURSE_SUBJECTS:
            category = keys[int(rng.integers(len(keys)))]
        level = _row_value(levels, i)
        if level not in _COURSE_LEVELS:
            level = _COURSE_LEVELS[int(rng.integers(len(_COURSE_LEVELS)))]
        topics, tools, outcomes = _COURSE_SUBJECTS[category]
        topic = topics[int(rng.integers(len(topics)))]
        tools = tuple(t for t in tools if t != topic) or tools
        out.append(g.expand(level, topic=topic, tool=tools[int(rng.integers(len(tools)))],
                            outcome=outcomes[int(rng.integers(len(outcomes)))],
                            year=str(2019 + int(rng.integers(6)))))
    return out


# ---------------------------------------------------------------------------
# Show titles
# ---------------------------------------------------------------------------

_SHOW_WORDS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "drama": {
        "adj": ("Quiet", "Long", "Last", "Bright", "Broken", "Distant", "Golden", "Small", "Open",
                "Hidden", "Lost", "Second"),
        "noun": ("Year", "Harbor", "Lighthouse", "Kingdom", "Garden", "Bridge", "Fire", "Wedding", "Inheritance", "Silence", "Promise", "Orchard", "Season", "River",
                 "Shore", "Letter", "House", "Winter", "Field", "Daughter", "Crossing", "Tide"),
    },
    "comedy": {
        "adj": ("Totally", "Mostly", "Accidentally", "Seriously", "Perfectly", "Barely", "Almost"),
        "noun": ("Fine", "Married", "Unemployed", "Adulting", "Engaged", "Divorced", "Vegan", "Sober", "Famous", "Employed", "Grown-Up", "Normal", "Organized",
                 "Single", "Retired", "Sorted"),
    },
    "thriller": {
        "adj": ("Silent", "Cold", "Dark", "Final", "Blind", "Deep", "Hollow", "Hidden", "Black"),
        "noun": ("Witness", "Signal", "Stranger", "Floor", "Tenant", "Passenger", "Key", "Shift", "Ledger", "Corridor", "Alibi", "Protocol", "Room", "Hour",
                 "Water", "Exit", "Frequency", "Pact"),
    },
    "action": {
        "adj": ("Last", "Iron", "Red", "Rogue", "Steel", "Zero", "Rapid", "Lethal", "Broken"),
        "noun": ("Line", "Strike", "Breach", "Ground", "Pursuit", "Engine", "Detonator", "Horizon", "Run", "Protocol", "Siege", "Extraction", "Target",
                 "Convoy", "Fortress", "Ascent", "Orbit"),
    },
    "romance": {
        "adj": ("Summer", "Second", "Sweet", "Little", "Unexpected", "Paper", "Late", "Lovely"),
        "noun": ("Hearts", "Chances", "Postcards", "Dances", "Detours", "Encounters", "Letters", "Mornings", "Promises", "Kisses", "Afternoons",
                 "Seasons", "Vows", "Weekends"),
    },
    "sci-fi": {
        "adj": ("Outer", "Final", "Silent", "Red", "Distant", "Parallel", "Synthetic", "Dark",
                "Lunar", "Hollow"),
        "noun": ("Signal", "Colony", "Singularity", "Pilgrim", "Ark", "Lattice", "Expanse", "Horizon", "Station", "Orbit", "Frontier", "Machine", "Drift",
                 "Array", "Meridian", "Echo", "Vessel"),
    },
    "horror": {
        "adj": ("Hollow", "Crimson", "Silent", "Rotten", "Pale", "Buried", "Whispering", "Dead"),
        "noun": ("Cellar", "Lantern", "Nursery", "Mirror", "Asylum", "Crossroads", "Scarecrow", "Hunger", "Attic", "Woods", "Chapel", "Well", "Orchard",
                 "Doll", "Marsh", "Harvest"),
    },
    "documentary": {
        "adj": ("Last", "Hidden", "Wild", "Great", "Secret", "Untold", "Frozen", "Living"),
        "noun": ("Ocean", "Glacier", "Savanna", "Volcano", "Bakery", "Orchestra", "Sky", "Bees", "Forest", "Coral Reef", "Rainforest", "Desert", "Kitchen",
                 "Planet", "Migration", "River", "Mountain", "Archipelago"),
    },
    "animation": {
        "adj": ("Little", "Brave", "Tiny", "Curious", "Magic", "Sleepy", "Clever", "Wandering"),
        "noun": ("Fox", "Dragon", "Penguin", "Pirate", "Balloon", "Bear", "Mouse", "Treehouse", "Robot", "Owl", "Lighthouse", "Kingdom", "Teapot", "Whale",
                 "Moon", "Garden", "Snail", "Comet"),
    },
    "crime": {
        "adj": ("Cold", "Dirty", "Blue", "Dead", "Quiet", "Crooked", "Lonely", "Narrow"),
        "noun": ("Case", "Street", "Docks", "Alley", "Verdict", "Badge", "Score", "Debt", "Ground", "Money", "Heat", "Ledger", "Confession", "Precinct",
                 "Harbor", "Motive", "Lead"),
    },
}

_SHOW_RULES: Dict[str, List[Rule]] = {
    "drama": ["The {adj} {noun}", "{noun} of {city}", "The {noun} Years", "{fname}",
              "{adj} {noun}", "After the {noun}", "Salt and {noun}", "The {surname}s",
              "A {adj} {noun} in {city}", "What the {noun} Knew"],
    "comedy": ["{adj} {noun}", "{fname} Is {adj} {noun}", "The {surname}s Are {adj} {noun}",
               "{fname} & {fname2}", "Welcome to {city}", "Not Quite {noun}",
               "My {relative} the {job}", "{fname} Gets a {thing}", "The {surname} Situation"],
    "thriller": ["The {adj} {noun}", "The {noun} in {city}", "{adj} {noun}", "The {city} {noun}",
                 "Nobody in {city}", "The {noun} at {surname} House", "{noun} Point",
                 "The {surname} {noun}"],
    "action": ["{adj} {noun}", "Operation {noun}", "The {noun}", "{noun} Protocol",
               "{city} {noun}", "Code {noun}", "{adj} {noun} {sequel}"],
    "romance": ["{adj} {noun}", "{season} in {city}", "Letters to {fname}",
                "The {noun} We Kept", "{fname} and {fname2}", "Love, {city}",
                "A {adj} {season}", "{adj} {noun} in {city}"],
    "sci-fi": ["The {adj} {noun}", "{noun} {n}", "{adj} {noun}", "Beyond the {noun}",
               "{noun} Protocol", "The Last {noun}", "{adj} {noun}: {sequel_word}"],
    "horror": ["The {adj} {noun}", "The {noun} of {surname} Hall", "Beneath the {noun}", "The {noun} on {surname} Lane",
               "Don't Open the {noun}", "{adj} {noun}", "What Lives in the {noun}"],
    "documentary": ["The {adj} {noun}", "Inside the {noun}", "The {noun}: A Year in the Life",
                    "Our {adj} {noun}", "Saving the {noun}", "{city}: The Untold Story",
                    "The {noun} Diaries", "Chasing the {noun}"],
    "animation": ["The {adj} {noun}", "{fname} and the {noun}", "{adj} {noun}",
                  "The {noun} Who Wanted More", "A {noun} Named {fname}",
                  "The {adj} {noun} Adventures"],
    "crime": ["{adj} {noun}", "The {surname} {noun}", "{city} Homicide", "{city} {noun}",
              "The {adj} {noun}", "Murder on {surname} Street", "The {city} Files"],
}

_SHOW_SLOTS: Dict[str, Tuple[str, ...]] = {
    "relative": ("Brother", "Mother-in-Law", "Uncle", "Ex", "Neighbor", "Roommate", "Boss"),
    "job": ("Plumber", "Wedding Planner", "Dentist", "Lifeguard", "Mayor", "Ghostwriter"),
    "thing": ("Dog", "Job", "Life", "Clue", "Roommate", "Promotion", "Hobby"),
    "season": ("Summer", "Autumn", "Winter", "Spring", "August", "December", "June"),
    "sequel": ("II", "2", "Rising", "Reloaded", "Returns"),
    "sequel_word": ("Origins", "Awakening", "Exodus", "Descent", "Reckoning", "Legacy"),
    "n": ("7", "9", "12", "47", "1999", "2049", "Zero", "One", "IX"),
}

_SPECIAL_RULES: List[Rule] = ["{fname} {surname}: Live in {city}", "A Very {surname} Christmas",
                              "{fname} {surname}: ((Unfiltered|Uncensored|Live at the Apollo|Homecoming))",
                              "The {adj} {noun}: A Special", "{city} Countdown"]


def show_titles(rng: np.random.Generator, size: int, kinds: Optional[Sequence] = None,
                genres: Optional[Sequence] = None) -> List[str]:
    """Film and series titles that follow the row's genre and type."""
    from misata.vocab_seeds import FIRST_NAMES, LAST_NAMES
    g = Grammar(dict(_SHOW_RULES, special=_SPECIAL_RULES), rng)
    cities = _cities()
    keys = list(_SHOW_WORDS)
    out: List[str] = []
    for i in range(size):
        genre = str(_row_value(genres, i) or "").lower()
        if genre not in _SHOW_WORDS:
            genre = keys[int(rng.integers(len(keys)))]
        kind = str(_row_value(kinds, i) or "").lower()
        symbol = "special" if kind == "special" else ("documentary" if kind == "documentary" else genre)
        words = _SHOW_WORDS["documentary" if symbol == "documentary" else genre]
        names = rng.integers(len(FIRST_NAMES), size=2)
        slots = {k: v[int(rng.integers(len(v)))] for k, v in _SHOW_SLOTS.items()}
        slots.update(adj=words["adj"][int(rng.integers(len(words["adj"])))],
                     noun=words["noun"][int(rng.integers(len(words["noun"])))],
                     fname=FIRST_NAMES[int(names[0])], fname2=FIRST_NAMES[int(names[1])],
                     surname=LAST_NAMES[int(rng.integers(len(LAST_NAMES)))],
                     city=cities[int(rng.integers(len(cities)))])
        out.append(g.expand(symbol, **slots))
    return out


# ---------------------------------------------------------------------------
# Lodging names
# ---------------------------------------------------------------------------

_LODGING_RULES: Dict[str, List[Rule]] = {
    "lodging": [
        (3, "The {tree} {house}[[ {city}]]"),
        (2, "{surname} House"),
        (1, "The {grand} at {place}"),
        (1, "{bird} {house} & Spa"),
        (1, "The {bird} & {tree}"),
        (3, "{place} {kind}[[ {city}]]"),
        (2, "{city} {place} {kind}"),
        (2, "Hotel {surname}[[ {city}]]"),
        (1, "The {surname} Arms"),
        (2, "{grand} {city}"),
        (2, "{bird} {house}[[ {city}]]"),
        (2, "The {grand} {place} {kind}"),
        (1, "{city} ((Hotel|Inn)) & Suites"),
        (1, "{place} Inn & Suites"),
        (1, "The {tree} at {place}"),
        (1, "{number} {street}"),
        (1, "Hotel {tree} {city}"),
    ],
    "tree": ["Linden", "Juniper", "Alder", "Willow", "Cedar", "Rowan", "Hawthorn", "Magnolia",
             "Birch", "Olive", "Larch", "Sycamore", "Laurel", "Aspen", "Elm", "Cypress"],
    "bird": ["Kestrel", "Wren", "Heron", "Swallow", "Kingfisher", "Lark", "Osprey", "Finch",
             "Curlew", "Starling", "Merlin", "Plover"],
    "house": ["House", "Lodge", "Inn", "Hotel", "Rooms", "Hall", "Retreat", "Residence"],
    "place": ["Harbor", "Riverside", "Lakeside", "Parkview", "Old Town", "Station", "Bridge Street",
              "Cathedral", "Market Square", "Bayfront", "Hillside", "Waterfront", "Garden",
              "Canal", "Seaview", "Castle", "Mill", "Northgate", "Southbank", "Union Square"],
    "kind": ["Hotel", "Inn", "Lodge", "Suites", "Boutique Hotel", "Resort", "Guesthouse",
             "Apartments", "Hotel & Spa", "Residences"],
    "grand": ["Grand", "Royal", "Imperial", "Regent", "Majestic", "Continental", "Metropole",
              "Belvedere", "Excelsior", "Palace"],
    "number": ["One", "Six", "Nine", "Twelve", "Fifty", "No. 7", "No. 21", "88", "The 14"],
    "street": ["Queen Street", "Mill Lane", "Harbour Row", "Park Place", "King's Road",
               "Water Street", "Market Street", "Church Lane", "Bridge Road"],
}


def lodging_names(rng: np.random.Generator, size: int,
                  cities: Optional[Sequence] = None) -> List[str]:
    """Hotel and guesthouse names, in the row's own city when it has one."""
    from misata.vocab_seeds import LAST_NAMES
    g = Grammar(_LODGING_RULES, rng)
    pool = _cities()
    out: List[str] = []
    for i in range(size):
        city = str(_row_value(cities, i) or "") or pool[int(rng.integers(len(pool)))]
        out.append(g.expand("lodging", city=city,
                            surname=LAST_NAMES[int(rng.integers(len(LAST_NAMES)))]))
    return out


# ---------------------------------------------------------------------------
# Stay reviews
# ---------------------------------------------------------------------------

#: Each aspect of a stay: the words that name it in a title, what a guest
#: says when it went well, what they say when it did not, and the titles
#: that name it either way.
_ASPECTS: Dict[str, Dict[str, List[Rule]]] = {
    "room": {
        "words": ["room", "rooms", "suite"],
        "pos": ["The room was {very}((spacious|bright|bigger than expected|beautifully decorated|immaculate|well laid out)), with {room_feature} and {room_feature2}.",
                "Our room on the {ordinal} floor ((was lovely|had everything we needed|felt like a proper retreat|looked over {landmark}))[[ and ((stayed cool|was warm and cosy)) all night]].",
                "((Loved|Really liked|Can't fault)) the room: {room_feature}, {room_feature2} and ((plenty of space for {companion}|a view of {landmark}|a {very}comfy armchair)).",
                "((We were upgraded to|They gave us)) a ((suite|corner room|junior suite|room with a terrace)) ((at no extra cost|as it was {occasion}|without us asking)), which was ((a lovely surprise|such a treat|really kind)).",
                "Room {room_no} is ((the one to ask for|a gem|perfect)): {room_feature} and ((a window seat|a little kitchenette|a reading corner|a free minibar)).",
                "We had ((the|a)) ((double|corner|garden|top-floor)) room ((at the back|facing {landmark}|off the courtyard)) and ((loved the light|slept like babies|never wanted to leave it)).",
                "Everything in the room ((just worked|was thought through|felt brand new)): {room_feature}, {room_feature2} and ((plugs where you need them|a decent mirror|a door that shut softly))."],
        "neg": ["The room was ((tiny|tired|dated|dark|cramped|freezing|stuffy)) and {room_fault}.",
                "Our room ((was nothing like the photos|hadn't been made up when we arrived|faced a brick wall|was next to the lift|was above the kitchen)), and {room_fault}.",
                "((Asked to change rooms|Had to move rooms)) after ((the first night|an hour|we found mould in the corner)) because {room_fault}.",
                "Room {room_no}: {room_fault}, and ((the kettle was broken|there was no hairdryer|one lamp worked|the safe was locked shut)). ((Disappointing|Not good enough|Poor)) for the price.",
                "((Opened|Walked into)) the room to find {room_fault}, and ((it took two days to fix|nobody seemed bothered|we asked to move straight away))."],
        "title_pos": ["((Lovely|Gorgeous|Spacious|Beautiful|Stylish|Cosy|Immaculate)) ((room|rooms))",
                      "((Huge|Spotless|Comfortable|Gorgeous)) ((room|suite)) ((on the {ordinal} floor|with a view|with a balcony|for {companion}))",
                      "((Upgraded to|Loved our)) ((a suite|the corner room|the junior suite|room {room_no}))",
                      "((Bright|Airy|Quiet|Calm)) ((room|bedroom)) ((overlooking|facing|above)) {landmark}",
                      "Room {room_no} is ((a winner|the best|a dream))",
                      "((Great|Lovely|Cosy)) {ordinal}-floor room"],
        "title_neg": ["((Tiny|Tired|Dated|Dirty|Freezing|Cramped)) ((room|rooms))",
                      "Room ((not as pictured|needs updating|was a let down|{room_no} was awful))",
                      "((Damp|Stuffy|Noisy|Smelly)) room ((by|next to|above)) ((the lift|the bar|the kitchen))",
                      "Room {room_no}: ((avoid|never again|not as pictured))"],
    },
    "bed": {
        "words": ["bed", "beds", "sleep", "mattress"],
        "pos": ["The bed was ((so comfortable|like sleeping on a cloud|huge and comfy|the comfiest ever)) and we ((slept brilliantly|had the best sleep in months|didn't want to get up|slept straight through)).",
                "((Best|Comfiest)) hotel bed ((I've ever slept in|we've had in years|in a long time)), with ((proper pillows|crisp cotton linen|a pillow menu|a {very}thick duvet)).",
                "((Super king|Huge|Proper)) bed, ((blackout blinds|heavy curtains|silent air con)) and ((we slept like logs|{companion} slept through for once|not a sound all night))."],
        "neg": ["The bed was ((rock hard|lumpy|sagging in the middle|far too small for two|two singles pushed together)) and ((neither of us slept|I woke up with a sore back|the springs creaked all night)).",
                "Couldn't sleep: ((the mattress was awful|the pillows were flat|the duvet was far too thin|the sheets felt damp))[[, and ((the curtains let the light in at five|the radiator clanked all night))]].",
                "The ((sofa bed|cot|extra bed)) for {companion} was ((broken|filthy|a thin mat on springs)) and ((nobody came to swap it|we had to ask three times))."],
        "title_pos": ["((Comfiest|Amazing|Wonderful|Heavenly)) ((beds|bed))",
                      "((Great|Best|Lovely)) sleep[[ in ages]]",
                      "((Slept|Rested)) ((like a baby|so well|beautifully))"],
        "title_neg": ["((Awful|Terrible|Uncomfortable|Lumpy)) ((beds|mattress))", "Couldn't sleep[[ a wink]]",
                      "((Sore back|No sleep|Rock hard bed)) ((all week|for {n} nights|again))"],
    },
    "bathroom": {
        "words": ["bathroom", "shower", "bath", "en suite"],
        "pos": ["The bathroom was ((spotless|modern|huge|gorgeous)) with {bath_feature} and {bath_feature2}.",
                "((Excellent|Fantastic|Brilliant)) shower[[, ((hot water straight away|great pressure|big enough for two))]], plus {bath_feature}.",
                "((Loved|Really loved)) the ((roll-top bath|walk-in shower|double sinks|heated floor)) and the ((local|lovely|refillable)) toiletries ((smelled amazing|were a nice touch)).",
                "((Huge|Gorgeous|Lovely)) bathroom with {bath_feature}, {bath_feature2} and ((proper|fluffy|enormous)) towels ((that were changed daily|warming on the rail|in a pile))."],
        "neg": ["The bathroom was ((grubby|tired|tiny|dated)): {bath_fault}[[ and {bath_fault2}]].",
                "The shower ((was a trickle|ran cold|flooded the floor|barely worked|had no curtain)) and ((nobody came to fix it|the extractor fan didn't work|the tiles were black with mould)).",
                "((No hot water|Cold showers)) ((two mornings running|for our whole stay|from day one)), and reception ((shrugged|said it was normal|never sent anyone))."],
        "title_pos": ["((Great|Lovely|Amazing|Powerful)) shower",
                      "((Beautiful|Spotless|Gorgeous)) ((bathroom|bath))",
                      "((Loved|Gorgeous)) the ((rain shower|bath|bathroom))"],
        "title_neg": ["((Dirty|Grubby|Awful|Mouldy)) bathroom",
                      "Shower ((didn't work|was freezing|was a trickle))", "((No|Barely any)) hot water",
                      "((Leaky|Broken|Filthy)) shower"],
    },
    "clean": {
        "words": ["clean", "spotless", "dirty", "filthy", "cleanliness", "housekeeping"],
        "pos": ["((Everything|The whole place|Every corner)) was ((spotless|immaculate|spotlessly clean)), and housekeeping ((came every day|left little treats|folded our clothes|never missed a thing)).",
                "((Really|So|Genuinely)) clean[[, even under the bed]]; you can tell ((they take pride in it|the team cares|it's well run)).",
                "((Housekeeping|The cleaners|{fname} from housekeeping)) ((did a brilliant job|were thorough|were lovely)): ((fresh towels|a turned-down bed|refilled water)) ((every day|each evening|whenever we came back))."],
        "neg": ["((Not|Far from)) clean: {dirt} and {dirt2}.",
                "Housekeeping ((never came|skipped two days|didn't change the towels|left the bins full)) and the room was ((filthy|grimy|dusty)) by ((day two|the end|the weekend))."],
        "title_pos": ["((Spotless|Spotlessly clean|Immaculate)) ((hotel|rooms|and comfortable))",
                      "((Clean|Spotless)) and ((stylish|friendly|quiet|central))",
                      "((Sparkling|Pristine|Spotless)) ((from top to bottom|everywhere|every day))"],
        "title_neg": ["((Dirty|Filthy|Grimy)) ((room|hotel|bathroom))",
                      "Cleanliness ((was poor|needs work|a real issue))",
                      "((Dust|Hair|Stains)) ((everywhere|on everything|in the room))"],
    },
    "staff": {
        "words": ["staff", "reception", "service", "team", "hosts"],
        "pos": ["The staff were ((so friendly|incredibly helpful|warm and welcoming|brilliant|lovely)), especially {fname} at reception who {staff_deed}.",
                "((Excellent|Fantastic|Faultless)) service from ((everyone|the whole team|the front desk|the concierge)); nothing was too much trouble.",
                "{fname} ((on the front desk|in the bar|on the night shift|at breakfast)) {staff_deed}, which ((made the stay|we really appreciated|made {companion} so happy)).",
                "((The concierge|{fname} the concierge|The doorman)) {staff_deed} and ((knew every good spot in {area}|remembered our names all week)).",
                "((From|Right from)) ((the porter|{fname} at the door|the welcome)) to ((the cleaners|the barman|checkout)), ((everyone|every single person)) ((was|seemed)) ((genuinely happy to help|on our side|lovely to deal with)).",
                "When ((it rained|our flight was cancelled|{companion} fell ill)), {fname} ((rebooked everything|found us a doctor|lent us umbrellas|kept the room for us)) ((without being asked|in minutes|at no charge))."],
        "neg": ["The staff ((were rude|couldn't care less|ignored us|seemed completely overwhelmed|argued with us)) and {staff_fault}.",
                "Reception ((lost our booking|charged us twice|refused to help|was unmanned at midnight|took a cash deposit nobody mentioned)) ((which was infuriating|and nobody seemed to care|and the manager never called back)).",
                "((Asked|Rang down|Called)) ((three times|twice|all evening)) about ((the heating|towels|a noisy neighbour|the broken safe)) and {staff_fault}.",
                "((Nobody|No one)) ((on the desk|at reception|in the bar)) ((knew|could tell us|bothered to check)) ((what time breakfast was|where the lift was|if the pool was open)), and {staff_fault}."],
        "title_pos": ["((Wonderful|Friendly|Fantastic|Brilliant|Lovely)) staff",
                      "((Excellent|Great|Faultless)) service", "Thank you {fname}",
                      "((Thank you|Thanks|Shout out)) to {fname} ((and the team|on reception|in the bar))",
                      "((Staff|Team)) ((made|saved|went above and beyond for)) {occasion}",
                      "((Warm|Genuine|Kind)) ((welcome|hosts|people))"],
        "title_neg": ["((Rude|Unhelpful|Useless)) staff", "((Terrible|Awful|Shocking)) service",
                      "((Staff|Reception|Management)) ((didn't care|let us down|ruined it))",
                      "((Shocking|Cold|Indifferent)) ((welcome|service|attitude))"],
    },
    "checkin": {
        "words": ["check-in", "checkin", "welcome", "arrival", "checkout"],
        "pos": ["Check-in was ((quick|seamless|easy)) and they ((let us in early|had our room ready at noon|gave us a welcome drink|walked us up to the room)).",
                "((Smooth|Easy|Fast)) check-in[[ even at midnight]], and ((checkout was just as easy|they stored our bags for free|they ordered us a taxi to the airport)).",
                "We ((arrived|got in)) at {time} after {journey} and ((were checked in within minutes|they had tea and cake waiting|the night porter couldn't have been nicer)).",
                "((Arrived|Rolled in|Got there)) ((hours early|on {weekday} morning|well before check-in)) and ((they had a room ready|they gave us a coffee while we waited|they took our bags so we could explore))."],
        "neg": ["Check-in took ((over an hour|forty minutes|ages)) and ((the room still wasn't ready at four|they had no record of our booking|they demanded an extra deposit)).",
                "Arrived at {time} after {journey} to ((a queue out the door|nobody at reception|a room that wasn't ready|a locked front door))."],
        "title_pos": ["((Easy|Smooth|Quick)) check-in", "((Warm|Lovely|Friendly)) welcome",
                      "((Early|Speedy|Fuss-free)) check-in ((after {journey}|at {time}|with a smile))"],
        "title_neg": ["((Chaotic|Slow|Awful)) check-in", "Check-in was a ((nightmare|shambles|joke))",
                      "((Waited|Queued|Stood)) ((an hour|ages|forty minutes)) to check in"],
    },
    "location": {
        "words": ["location", "located", "central", "setting", "position"],
        "pos": ["The location is ((perfect|unbeatable|ideal)), {walk} from {landmark} in {area}.",
                "((Great|Brilliant|Excellent)) location for ((exploring {area}|a city break|a work trip|walking everywhere))[[, with {nearby} on the doorstep]].",
                "((Couldn't|Can't)) ask for a better location: {walk} to {landmark} and {nearby} ((round the corner|across the street|downstairs)).",
                "((Perfectly|Really well|Brilliantly)) placed for {activity}, with {nearby} ((nearby|on the corner)) and {landmark} {walk} away."],
        "neg": ["The location ((is miles from anything|felt unsafe at night|is on a busy main road|is nowhere near the centre)) and ((taxis cost a fortune|there's nothing nearby|the walk back was grim)).",
                "((Badly|Poorly)) located: ((a forty-minute bus into {area}|next to a building site|right under the flight path|on an industrial estate)).",
                "((Getting to|Reaching|Walking to)) {landmark} took ((forty minutes|over an hour|two buses)), ((nothing like|not the|far from the)) \"((short walk|central location|easy access))\" ((they advertise|on the website|we were promised))."],
        "title_pos": ["((Perfect|Great|Unbeatable|Central)) location", "((Great|Ideal)) location in {area}",
                      "Steps from {landmark}", "((Right by|Next to|Close to|Moments from)) {landmark}",
                      "((Great|Handy|Ideal)) for {activity}",
                      "((Quiet|Central|Brilliant)) spot near {nearby}"],
        "title_neg": ["((Terrible|Awkward|Poor)) location", "Location ((not as described|is a long way out))",
                      "((Miles from|Nowhere near|Far from)) {landmark}",
                      "((Isolated|Awkward|Noisy)) ((spot|location|street))"],
    },
    "breakfast": {
        "words": ["breakfast", "brunch"],
        "pos": ["Breakfast was ((excellent|superb|a highlight|worth getting up for)), with {food} and {food2}.",
                "((Loved|Really enjoyed)) the breakfast[[ on the terrace]]: {food}, {food2} and ((proper coffee|fresh orange juice|endless tea)).",
                "((The chef|{fname} in the kitchen)) made ((us|{companion})) {food} to order every morning[[, ((what a treat|absolutely delicious))]].",
                "((Every|Each)) morning ((there was|we found|they laid out)) {food}, {food2} and ((still-warm bread|a pot of good coffee|fruit from the garden)) ((on the terrace|by the window|in the conservatory))."],
        "neg": ["Breakfast was ((awful|disappointing|a let down)): {food_fault} and {food_fault2}.",
                "Paid extra for breakfast and ((it was not worth it|the food was lukewarm|half of it had run out by {time})).",
                "((Came down|Got down|Turned up)) at ((nine|half eight|ten to ten)) to {food_fault} and {food_fault2}, and ((nobody came to clear the tables|they were already packing up|the coffee machine was broken))."],
        "title_pos": ["((Amazing|Delicious|Great|Superb)) breakfast", "Breakfast was a highlight",
                      "((Best|Lovely|Great)) breakfast ((in {area}|on the terrace|we've had))",
                      "((Come for|Stay for)) the {food}", "((Amazing|Fresh|Lovely)) {food}"],
        "title_neg": ["((Poor|Awful|Disappointing)) breakfast", "Breakfast not worth it",
                      "((Cold|Sad|Grim)) breakfast", "Breakfast ((ran out|was chaos|let it down))"],
    },
    "noise": {
        "words": ["quiet", "noise", "noisy", "peaceful"],
        "pos": ["((Really|So|Lovely and)) quiet at night[[ despite being in the centre]], and ((we slept with the window open|we didn't hear a thing|you'd never know {landmark} was so close)).",
                "((Slept|Rested)) ((beautifully|soundly|like logs)) - ((no traffic|not a sound|nothing but birdsong)) ((even though|though|despite the fact)) {landmark} is ((so close|just there|round the corner))."],
        "neg": ["((So|Incredibly|Unbearably)) noisy: {noise} ((until 2am|all night|from six in the morning)).",
                "((Couldn't|Didn't)) sleep for the noise from {noise}, and the earplugs they gave us ((didn't help|were a joke))."],
        "title_pos": ["((Peaceful|Quiet|Calm)) and ((comfortable|relaxing|central))", "Quiet and peaceful",
                      "((Blissfully|Wonderfully|So)) quiet",
                      "((Silent|Peaceful|Restful)) nights[[ near {landmark}]]",
                      "((Quiet|Calm)) ((retreat|haven|oasis)) in {area}"],
        "title_neg": ["((Way too|Very|Unbearably)) noisy", "Noise all night",
                      "((Kept awake|Woken up)) by {noise}", "((Paper-thin|Thin)) walls"],
    },
    "view": {
        "words": ["view", "views"],
        "pos": ["The view ((from our balcony|from the room|from the rooftop bar)) was ((stunning|breathtaking|worth every penny)), ((right over {landmark}|across the rooftops of {area}|out to the hills)).",
                "((Woke up|Had coffee|Watched the sun rise)) ((to|with|over)) ((a view of|a clear view of|the most beautiful view of)) {landmark}[[ every morning]]."],
        "neg": ["((Paid extra for|Booked)) a ((sea|city|river)) view and ((got a car park|looked straight at scaffolding|could barely see the water))."],
        "title_pos": ["((Stunning|Breathtaking|Incredible)) views", "Room with a view of {landmark}",
                      "((Waking up to|Wow,)) ((that|the)) view of {landmark}"],
        "title_neg": ["View ((was a car park|not as advertised|was scaffolding))"],
    },
    "pool": {
        "words": ["pool", "spa", "gym"],
        "pos": ["The pool ((was gorgeous|was heated and never busy|was perfect for the kids)) and ((the spa was a real treat|loungers were always free|the bar did great cocktails|the gym had everything)).",
                "((Spent|Whiled away|Lost)) ((every afternoon|hours|a whole day)) ((by the pool|in the spa|on the loungers)) ((after {activity}|with a book|with {companion}))."],
        "neg": ["The pool ((was closed for the whole stay|was freezing|was dirty|was packed by eight)) and ((nobody told us before booking|the spa was fully booked|the gym was a cupboard))."],
        "title_pos": ["((Lovely|Fantastic|Beautiful)) pool", "Great ((pool and spa|spa))",
                      "((Pool|Spa|Hot tub)) ((heaven|bliss|was the highlight))",
                      "((Gorgeous|Great|Quiet)) ((pool|spa)) ((after {activity}|all to ourselves))"],
        "title_neg": ["Pool ((closed|was filthy|was freezing))",
                      "((Pool|Spa|Gym)) ((closed|out of action|shut)) ((all week|for {n} nights|without warning))"],
    },
    "value": {
        "words": ["value", "price", "money", "penny"],
        "pos": ["((Great|Excellent|Brilliant)) value[[ for {n} nights]] and ((no hidden charges|the rate included breakfast|far better than the chains nearby)).",
                "((For|At)) ((what we paid|the price|that rate)), ((it was a bargain|we got far more than expected|nothing comes close)) in {area}."],
        "neg": ["((Overpriced|Not worth the money|A rip-off)) for what you get[[, especially with the ((resort fee|parking charge|city tax)) on top]]."],
        "title_pos": ["((Great|Excellent|Good)) value", "Worth every penny",
                      "((Bargain|Brilliant value|A steal)) ((for {area}|for {n} nights|in {month}))",
                      "((Worth|Well worth)) ((the money|every penny|the splurge))"],
        "title_neg": ["((Overpriced|Poor value))", "Not worth the money",
                      "((Hidden|Extra|Silly)) ((charges|fees)) ((everywhere|for everything))",
                      "((Steep|Too much|Pricey)) for ((what you get|{n} nights|a basic room))"],
    },
    "wifi": {
        "words": ["wifi", "wi-fi", "internet"],
        "pos": ["The wifi was ((fast|reliable|good enough for video calls)) and ((free|easy to connect to)), ((which made it easy to work|handy for a work trip))."],
        "neg": ["The wifi ((kept dropping|barely worked|cost extra|didn't reach our room)), ((useless for a work trip|so I worked from a cafe))."],
        "title_pos": ["Fast wifi and a good desk",
                      "((Fast|Solid|Reliable)) wifi ((for work|everywhere|even by the pool))",
                      "((Great|Easy)) for working ((remotely|on the go))"],
        "title_neg": ["((Useless|Terrible)) wifi", "((No|Patchy|Pay-per-day)) wifi",
                      "((Couldn't|Impossible to)) work ((from the room|here))"],
    },
    "parking": {
        "words": ["parking"],
        "pos": ["((Easy|Free|Secure)) parking ((on site|right outside|in the garage)), which is rare in {area}."],
        "neg": ["Parking ((cost a fortune|was full every night|was a nightmare|is miles away)) and ((nobody mentioned it|the barrier kept breaking))."],
        "title_pos": ["((Easy|Free)) parking",
                      "((Handy|Secure|Free)) parking ((on site|by the door|for {n} nights))"],
        "title_neg": ["Parking ((nightmare|was a joke))", "((Expensive|No|Impossible)) parking"],
    },
    "dinner": {
        "words": ["restaurant", "dinner", "bar", "cocktails"],
        "pos": ["Dinner in the hotel restaurant was ((superb|a highlight|excellent)): the {dish} ((was perfect|melted in the mouth|was the best we had in {area})).",
                "The bar ((makes|does|serves)) ((brilliant|proper|creative)) cocktails[[ - ask {fname} for the house special]].",
                "((Ate|Dined|Had dinner)) in ((twice|three times|every night)) - the {dish} ((was the star|is a must|was faultless)) and ((the service was warm|the wine was well priced|the desserts were huge))."],
        "neg": ["Dinner in the restaurant was ((overpriced|bland|a let down)) and the {dish} ((arrived cold|was tiny|took an hour)).",
                "The bar ((closed at ten|had no staff|ran out of ice|charged a fortune for two drinks))."],
        "title_pos": ["((Excellent|Superb|Lovely)) restaurant", "((Great|Brilliant)) cocktails in the bar",
                      "((Try|Order|Don't miss)) the {dish}"],
        "title_neg": ["((Poor|Overpriced|Disappointing)) restaurant", "((Cold|Overpriced|Bland)) {dish}"],
    },
    "family": {
        "words": ["family", "kids", "children", "family-friendly"],
        "pos": ["((Brilliant|Great|Perfect)) for families: ((a kids' club|a cot ready in the room|board games at reception|a children's menu)) and ((the staff loved {companion}|a paddling pool|colouring books at dinner)).",
                "{companion} ((had a ball|didn't want to leave|made friends by the pool|loved the welcome pack)).",
                "((Travelling|Staying|Came)) with {companion} and ((the staff|the whole team|everyone)) ((made a fuss of them|had toys ready|sorted a cot and a high chair))."],
        "neg": ["Not ((family-friendly|great with kids|set up for children)) at all: ((no cot|no high chairs|glares at our toddler|nowhere for buggies)).",
                "((The family room|Our family room)) was ((tiny|a twin with a camp bed|nothing like advertised)) for four of us."],
        "title_pos": ["((Perfect|Great|Brilliant)) for families", "Kids loved it",
                      "((Great|Brilliant|Perfect)) with {companion}",
                      "((Fun|Easy|Relaxed)) family ((break|holiday|stay))"],
        "title_neg": ["Not family-friendly", "((Unwelcoming|Hostile|Awkward)) with {companion}"],
    },
    "style": {
        "words": ["decor", "design", "building", "style", "stylish"],
        "pos": ["The ((decor|design|building)) is ((gorgeous|stunning|so stylish|full of character)): ((original tiles|a sweeping staircase|velvet armchairs|local artwork|a glass atrium)) ((everywhere|in the lobby|on every floor))."],
        "neg": ["The ((decor|building|whole place)) ((is tired|feels unloved|needs updating|looks nothing like the photos)): ((peeling wallpaper|scuffed doors|a broken lift|dim corridors))."],
        "title_pos": ["((Stylish|Gorgeous|Beautiful|Characterful)) ((hotel|building|decor))",
                      "((Characterful|Beautiful|Charming)) ((old building|interiors|lobby))",
                      "((Boutique|Design|Art deco)) ((gem|beauty|charm))"],
        "title_neg": ["((Tired|Dated|Shabby)) ((decor|building|hotel))",
                      "((Shabby|Faded|Tatty)) ((and dated|interiors|corridors))"],
    },
    "climate": {
        "words": ["air con", "air conditioning", "heating", "temperature"],
        "pos": ["The air con was ((quiet|easy to adjust|a lifesaver in the heat)) and ((the room stayed cool|we slept well|it never rattled))."],
        "neg": ["The ((air con|heating)) ((didn't work|was stuck on full|rattled all night|couldn't be turned off)) and ((the room was like a sauna|we froze|nobody came to fix it))."],
        "title_pos": ["((Lovely|Cool|Comfortable)) rooms even in the heat",
                      "((Cool|Comfy|Perfect)) ((room|temperature)) ((all night|in a heatwave|in {month}))",
                      "((Cosy|Warm|Toasty)) in {month}"],
        "title_neg": ["((Broken|No)) air con", "Heating ((stuck on|didn't work))",
                      "((Too hot|Too cold|Freezing)) ((to sleep|all night|in {month}))"],
    },
}

#: Clauses about each aspect: who or what it is about, and what a guest says
#: of it when it went well or badly. Composed per sentence, so the same
#: observation reaches the page in many wordings.
_CLAUSES: Dict[str, Dict[str, List[Rule]]] = {
    "room": {
        "subj": ["the room", "our room", "the bedroom", "room {room_no}", "our room on the {ordinal} floor",
                 "the suite", "our corner room", "the whole room", "the twin room", "the double we had",
                 "our family room", "the attic room", "our garden room", "the deluxe room",
                 "the room they gave us", "our {ordinal}-floor room"],
        "pos": ["was {very}((spacious|bright|stylish|cosy|quiet|airy))",
                "had {room_feature} and {room_feature2}", "looked out over {landmark}",
                "was bigger than the photos ((suggested|let on))",
                "felt like a proper ((retreat|home from home|treat))",
                "was ((beautifully|tastefully|thoughtfully)) decorated",
                "stayed ((cool|comfortable)) even in the ((afternoon heat|middle of summer))",
                "was ((warm and cosy|toasty)) after a day of {activity}",
                "had everything we needed and then some",
                "had ((a record player and vinyl|a stack of local guidebooks|a hammock on the terrace|a tiny library|board games)) ((we actually used|that {companion} loved|for rainy afternoons))",
                "came with {room_feature}, which was a nice touch",
                "was ready ((early|by noon|when we arrived))",
                "smelled ((fresh|of lavender|lovely)) and was ((spotless|immaculate))",
                "had ((a deep window sill|a little dressing table|a velvet sofa|exposed brick walls|a four-poster bed))",
                "was ((Scandi-style|art deco|rustic|minimalist|old-fashioned in a charming way)) and ((really calm|very relaxing|full of light))",
                "got the ((morning|evening|afternoon)) sun, perfect for ((reading|a lie-in|coffee by the window))",
                "was kitted out with ((good art|local prints|plants|vintage furniture)) and {room_feature}",
                "came ((stocked|set up)) with ((a fruit bowl|local snacks|a fridge of soft drinks|fresh flowers|a welcome note from {fname}))",
                "((overlooked|faced|backed onto)) ((a quiet courtyard|{street} Street|the garden|{landmark})) and ((got lovely light|stayed quiet|had a little table by the window))",
                "was ((cleverly|nicely|really well)) ((laid out|designed|thought through)), with {room_feature} ((by the window|in the corner|next to the bed))",
                "had ((a proper|a decent|a generous)) amount of ((storage|hanging space|drawer space|room to spread out))",
                "was ((tucked away|at the end of the corridor|up in the eaves|round the back)) and ((blissfully|lovely and|wonderfully)) ((peaceful|quiet|still))",
                "((overlooked|looked onto|faced)) ((the garden|a leafy courtyard|{landmark}|the rooftops|a quiet side street)) and ((caught the sunset|got lovely light|stayed cool))",
                "was ((ready|made up|aired)) ((with the heating on|with the windows open|with a jug of water and glasses)) when we ((arrived|came back from {activity}))",
                "had ((thick|heavy|proper)) ((walls|doors|curtains)), so we ((never heard the neighbours|slept through till nine|didn't hear {landmark} at all))",
                "((easily|happily|comfortably)) fitted ((the four of us|{companion} and our luggage|two cases and a pushchair))",
                "had {room_feature2} and a ((little|small|neat)) ((sitting area|desk nook|balcony table)) ((for morning coffee|for a nightcap|where we planned each day))",
                "((had|came with)) a ((comfy|deep|squashy)) ((armchair|window seat|sofa)) ((perfect for reading|where {companion} napped|that caught the evening sun))",
                "((felt|seemed)) ((brand new|freshly renovated|recently done up)), down to ((the taps|the light switches|the wardrobe handles))"],
        "neg": ["was ((tiny|tired|dated|dark|cramped|freezing|stuffy|shabby))",
                "smelled of ((damp|smoke|old carpet|bleach))",
                "was nothing like the ((photos|website|booking page))",
                "faced ((a brick wall|the bins|a car park|the kitchen vents))", "had {room_fault}",
                "hadn't been ((made up|cleaned|aired)) when we ((arrived|got back at {time}))",
                "was ((right next to|opposite|above)) the ((lift|ice machine|bar|laundry))",
                "needs a ((serious|complete)) refurb", "was far too ((hot|cold)) and {room_fault}",
                "had ((a broken blind|a wobbly table|no wardrobe|one tiny window|sockets nowhere near the bed))",
                "was ((clearly|obviously)) the worst in the building, ((overlooking|beside|above)) ((the service yard|the boiler room|the loading bay))",
                "felt more like a ((hostel|student flat|storage cupboard|motel)) than a hotel",
                "((smelled|reeked)) of ((smoke|bleach|old carpet|damp towels)) ((the whole stay|from the moment we walked in|however long we aired it))",
                "had ((sticky|grubby|marked)) ((walls|furniture|light switches)) and {room_fault}",
                "was ((half the size|nothing like the size)) of the ((one in the photos|room we booked|description))",
                "((overlooked|faced|backed onto)) ((a noisy road|the kitchen extractor|a nightclub|a car park)) and ((the window didn't shut|the blinds were broken|there were no curtains))",
                "((wasn't ready until|wasn't ready till|was still being cleaned at)) ((five|six|half four|{time})) ((despite|even though|after)) ((a 2pm check-in|us booking months ago|three phone calls))",
                "had ((no|barely any)) ((natural light|storage|space to open a suitcase)) and {room_fault}",
                "((had|still had)) ((the previous guest's|someone else's)) ((rubbish|towels|coffee cups)) in it when we ((walked in|arrived at {time}))",
                "((was|felt)) ((freezing|damp|stuffy)) ((every night|from day one|after {weekday})), and ((the fan|the radiator|the window)) ((didn't help|made it worse|was broken))"],
    },
    "bed": {
        "subj": ["the bed", "the mattress", "our bed", "the king-size bed", "the bedding"],
        "pos": ["was ((so comfortable|like sleeping on a cloud|huge and comfy|heavenly))",
                "gave us the best sleep we've had in ((months|ages|years))",
                "was ((firm but comfy|just right|perfect for my back))",
                "came with ((crisp cotton sheets|a {very}thick duvet|proper feather pillows|a pillow menu))",
                "made it hard to get up ((for breakfast|before ten|in the morning))",
                "((was|felt)) ((wonderfully|beautifully|perfectly)) ((soft|firm|made)) with ((crisp|fresh|heavy)) ((linen|sheets|cotton))",
                "had ((enough|loads of|plenty of)) pillows ((for a fort|to choose from|for both of us))"],
        "neg": ["was ((rock hard|lumpy|sagging|creaky|tiny)) and we ((barely slept|both woke up sore|kept rolling into the middle))",
                "felt ((damp|gritty|ancient))",
                "was two singles ((pushed together|with a gap in the middle))",
                "had ((stains|holes|bobbles)) all over it",
                "creaked every time ((one of us moved|we turned over))",
                "((smelled|felt)) ((musty|damp|unwashed)) and the ((pillows|sheets|duvet)) ((were stained|had hairs on|were thin))"],
    },
    "bathroom": {
        "subj": ["the bathroom", "the shower", "the en suite", "the bath", "the bathroom in room {room_no}"],
        "pos": ["was ((spotless|modern|huge|gorgeous|sparkling))", "had {bath_feature} and {bath_feature2}",
                "had ((great|fantastic|proper)) water pressure",
                "was ((hot|piping hot)) ((straight away|within seconds))",
                "came with ((lovely|local|refillable)) toiletries that smelled ((amazing|of citrus|of cedar))",
                "((smelled|was)) ((fresh|lovely|clean)) with {bath_feature} and ((proper towels|thick bathrobes|slippers))",
                "was ((bigger than|as big as|nearly the size of)) ((our kitchen|our bedroom at home|most hotel rooms))",
                "((had|offered)) ((a bath AND a shower|a separate loo|plenty of space)) and {bath_feature}"],
        "neg": ["had {bath_fault} and {bath_fault2}", "was ((grubby|tired|tiny|dated|freezing))",
                "((ran cold|was a trickle|flooded the floor)) ((every morning|twice|on day one))",
                "smelled ((awful|of drains|musty))", "hadn't been cleaned ((properly|in a while|at all))",
                "had ((a door that didn't lock|no shelf|no hooks|a light that buzzed)) and {bath_fault}",
                "((leaked|dripped|flooded)) ((into the bedroom|under the door|all over the floor)) ((every time we showered|on the first night|twice))"],
    },
    "clean": {
        "subj": ["the room", "everything", "the whole hotel", "the lobby", "every corner", "the bathroom", "{hotel}"],
        "pos": ["was ((spotless|immaculate|sparkling|spotlessly clean))", "was ((faultless|brilliant|so thorough)) every day",
                "smelled ((fresh|clean|lovely)) ((every day|from the moment we arrived))",
                "was cleaner than ((our house|most hotels we've stayed in|any hotel in {area}))",
                "((was|looked)) ((freshly|properly|thoroughly)) ((cleaned|done|made up)) ((every day|each afternoon|while we were out))",
                "((had|showed)) ((not a speck of dust|no marks anywhere|gleaming surfaces)) ((anywhere|in the room|even in the corners))"],
        "neg": ["was ((filthy|grimy|dusty|sticky))", "had {dirt} and {dirt2}",
                "((needed|could have done with)) a ((deep clean|proper clean|good scrub))",
                "((hadn't|had not)) been ((hoovered|dusted|wiped down)) ((for days|in weeks|before we arrived))"],
    },
    "staff": {
        "subj": ["the staff", "the team", "the front desk", "the night staff", "the bar staff",
                 "the reception team", "the concierge", "the housekeepers", "the duty manager",
                 "the waiting staff", "the porters", "{fname} on reception", "the breakfast team",
                 "the owners"],
        "pos": ["were ((so friendly|incredibly helpful|warm and welcoming|brilliant|lovely|genuinely kind))",
                "couldn't do enough for us", "made {companion} feel ((so welcome|at home|special))",
                "knew ((every good spot|the best restaurants|all the shortcuts)) in {area}",
                "remembered our names ((from day one|all week|every morning))", "{staff_deed}",
                "sorted ((a cot|a birthday cake|an early breakfast|a taxi at 4am|a late checkout)) without ((any fuss|us even asking|a charge))",
                "chatted with {companion} like ((old friends|family|regulars))",
                "spoke ((four|five|several)) languages and ((switched between them|helped everyone))",
                "recommended ((a tiny wine bar|a jazz club|the best brunch spot|a walk along the river)) that ((made our trip|we'd never have found))",
                "((booked|found|got)) us ((a table|seats|a taxi|a babysitter|a guide)) ((at short notice|for {weekday} night|when everywhere was full)), ((all with|always with)) a smile",
                "((wrote out|drew|printed)) ((a list|a little map|directions)) of ((their favourite|the best|hidden)) ((bars|bakeries|walks|viewpoints)) ((around {area}|near {landmark}|off {street} Street))",
                "((went out of their way|bent over backwards|did everything they could)) when ((our luggage went missing|{companion} was poorly|our flight was cancelled|it poured all week))",
                "((knew|learned|used)) ((our names|{companion}'s name|our coffee order)) by ((the second day|breakfast on day one|the end of the first evening))",
                "((greeted|welcomed|looked after)) us ((like old friends|by name|with a big smile)) ((every time we came in|from day one|all week))",
                "((sorted|fixed|dealt with)) ((a leaking tap|the heating|a lost key|our late check-in|a mix-up with the booking)) ((within minutes|without a fuss|before we'd finished asking))",
                "((gave us|shared|wrote down)) ((brilliant|spot-on|insider)) tips for ((dinner|{activity}|a quiet beach|the best viewpoints)) ((every evening|each day|on our first night))",
                "((noticed|remembered|found out)) it was {occasion} and ((left a card|sent up fizz|added a little cake|decorated the room))",
                "((kept|held)) ((our bags|the kitchen open|a table)) for us ((after checkout|until late|when we were running behind))",
                "((laughed|joked|chatted)) with us ((every morning|over breakfast|at the bar)) and ((made us feel like regulars|knew our plans for the day|asked about {activity}))",
                "((went|walked|drove)) ((out of their way|round the block|to the pharmacy)) to ((find|fetch|get)) ((plasters|a charger|a cot|medicine)) for {companion}"],
        "neg": ["were ((rude|dismissive|unhelpful|nowhere to be seen))",
                "((ignored|forgot|overcharged)) us ((twice|more than once|on the last night))",
                "couldn't ((care less|answer a simple question|find our booking))",
                "argued with us about ((the bill|the deposit|our booking))",
                "seemed ((completely overwhelmed|short-staffed|fed up))",
                "((laughed|shrugged|rolled their eyes)) when we ((complained|asked for help|mentioned the {room_fault_short}))",
                "((charged|billed)) us for ((a minibar we never touched|an extra night|breakfast we didn't have))",
                "((sent|gave)) us to ((the wrong room|a room still being cleaned|an annexe across {street} Street)) ((twice|at {time}|on the first night))",
                "((lost|forgot|mixed up)) ((our airport taxi|the cot we asked for|our wake-up call|the dinner booking)) ((on {weekday}|twice|at the last minute))",
                "((took|needed)) ((twenty minutes|half an hour|an age)) to ((answer the phone|bring towels|find a manager|print a receipt))",
                "((ignored|talked over|walked past)) us ((at the desk|at breakfast|in the bar)) while ((chatting to each other|on their phones|serving their friends))",
                "((promised|said they would|swore they'd)) ((fix the shower|move us|call a technician|refund the deposit)) and ((never did|forgot entirely|then went off shift))",
                "((made us|had us)) ((wait|queue|stand around)) ((for ages|at {time}|on {weekday})) with ((no apology|no explanation|our luggage))",
                "((blamed|accused)) ((us|{companion})) for ((the broken lamp|the noise|a stain that was already there)) and ((wanted|tried)) to charge us"],
    },
    "checkin": {
        "subj": ["check-in", "checkout", "our arrival"],
        "pos": ["was ((quick|seamless|easy|painless)) at {time}",
                "took ((two minutes|no time at all|seconds))",
                "came with ((a welcome drink|cookies|a glass of fizz|a map of {area}))",
                "was ((warm|friendly|lovely)) even after {journey}",
                "((was|felt)) ((personal|relaxed|unhurried)), with ((a tour of the hotel|tips for {area}|a glass of something cold))",
                "((ran|went)) ((like clockwork|without a hitch|so smoothly)) ((despite|even with|after)) {journey}"],
        "neg": ["took ((over an hour|forty minutes|ages))",
                "was a ((shambles|nightmare|mess)) ((at {time}|on {weekday}))",
                "involved ((a surprise deposit|an argument|a forty-minute queue))",
                "went wrong when they ((lost our booking|gave our room away|charged the wrong card))",
                "((was|got)) ((held up|delayed|stuck)) by ((a broken card machine|one person on the desk|a coach party))"],
    },
    "location": {
        "subj": ["the location", "the hotel", "where it sits", "the neighbourhood", "{hotel}", "the area",
                 "the street", "the setting", "the corner of {area} it sits in", "the position"],
        "pos": ["is ((perfect|unbeatable|ideal|spot on))", "is {walk} from {landmark}",
                "puts you {walk} from {landmark}", "is ((right by|close to|handy for)) {nearby}",
                "makes it easy to ((explore|walk around|get to know)) {area}",
                "is ((tucked away on|right on|just off)) {street} ((Street|Road|Avenue)), ((quiet but central|close to everything|a lovely spot))",
                "meant we ((never needed a taxi|walked everywhere|could pop back between outings))",
                "has ((a bakery|a tram stop|a little market|three good restaurants|a launderette)) ((on the corner|two doors down|across the road)) and {landmark} ((at the end of the street|a short walk away))",
                "could not be ((handier|more central|better placed)) for ((the {snack} stalls|{landmark}|the station|the evening crowds))",
                "sits on a ((quiet|leafy|cobbled|lively)) street ((off|near|behind)) {street} ((Street|Road|Square)), ((yet|and still|but)) ((close to everything|ten minutes from {landmark}|right in the thick of it))",
                "put ((us|everything)) within ((walking distance|a short bus ride|easy reach)) of (({landmark}|the best restaurants|the night market|the old harbour|the hiking trails))",
                "was ((handy|ideal|perfect)) for ((early starts|late nights|{activity}|getting the first train out))",
                "((is|was)) ((just|only)) {walk} from {landmark}, ((so we walked everywhere|which was perfect for {activity}|so the car stayed parked))",
                "((gave|offered)) us ((the best of both worlds|peace and quiet|easy access to everything)): {nearby} ((nearby|round the corner)) and {landmark} {walk} away",
                "((felt|was)) ((safe|lively|relaxed)) ((day and night|at all hours|even late at night)), with {nearby} ((open late|just down the road))",
                "was ((a great|the perfect|an ideal)) base for {activity} and ((exploring {area}|day trips|evenings by {landmark}))",
                "((let|allowed)) us ((stroll|wander|pop)) to {landmark} ((before breakfast|after dinner|whenever we liked)) and back ((in no time|within minutes|easily))"],
        "neg": ["is ((miles from anything|on a busy main road|nowhere near the centre|a long way out))",
                "felt ((unsafe|a bit sketchy|deserted)) at night",
                "is ((next to a building site|under the flight path|on an industrial estate))",
                "means a ((forty-minute|long|pricey)) ((bus|taxi|trek)) into {area}",
                "((meant|involved)) ((a long walk|a steep climb|two buses|an expensive taxi)) ((to get anywhere|back every night|to {landmark}))",
                "((was|felt)) ((cut off|isolated|stuck out on a ring road)) with ((nothing|no shops|no restaurants)) ((nearby|within walking distance|after eight))"],
    },
    "breakfast": {
        "subj": ["breakfast", "the breakfast buffet", "the morning spread", "breakfast on the terrace",
                 "the breakfast spread", "the morning buffet", "the cooked breakfast",
                 "breakfast in the garden", "the continental"],
        "pos": ["was ((excellent|superb|a highlight|worth getting up for))", "had {food} and {food2}",
                "came with ((proper coffee|fresh orange juice|endless tea|a view of {landmark}))",
                "was cooked to order[[ by {fname}]]",
                "kept us going until ((dinner|late afternoon|we got back))",
                "had a ((proper|huge|generous)) choice including {food} and ((local honey|homemade jam|cured meats|three kinds of bread))",
                "was served ((until eleven|at the table|in the garden|with a smile)), which ((suited us|was perfect after a late night))",
                "((changed|varied)) every day: {food} on {weekday}, ((waffles|a full fry-up|dim sum|crepes|huevos rancheros)) the next",
                "((started|set us up for)) ((every|each)) day ((perfectly|properly|beautifully)), ((especially|above all)) the {food}",
                "had ((a chef|{fname}|a lovely lady|a young lad)) ((making|flipping|cooking)) ((omelettes|pancakes|eggs|crepes)) to order ((by the window|at a little station|right in front of you))",
                "((offered|had)) ((gluten-free|vegan|dairy-free|kids')) options ((without fuss|clearly labelled|that actually tasted good))",
                "had ((everything|all sorts|plenty)) from {food} to {food2}",
                "((featured|included|came with)) ((local|homemade|freshly baked)) ((bread|pastries|jams|yoghurt)) and {food}",
                "((was|felt)) ((generous|unhurried|relaxed)) and ((the coffee kept coming|nobody rushed us|we lingered until eleven))",
                "((ended up being|turned out to be|was easily)) ((the best meal of the day|the highlight of each morning|worth the stay alone)), thanks to {food}"],
        "neg": ["was ((awful|disappointing|a let down|chaotic))", "meant {food_fault} and {food_fault2}",
                "was ((not worth the extra|overpriced for what it was))",
                "had run out of ((everything|eggs|coffee|bread)) by ((nine|half nine|ten))",
                "((ran out of|had no)) {food} by ((half eight|nine|the time we came down))",
                "((was|felt)) ((rushed|chaotic|cramped)) with ((tables uncleared|a long queue|no free seats)) ((every morning|at nine|on {weekday}))",
                "((served|offered)) {food_fault} and ((nothing else|little else|not much more))",
                "((cost|was)) ((extra|a fortune|far too much)) for {food_fault} ((and a stale croissant|and weak tea|in a noisy room))"],
    },
    "noise": {
        "subj": ["the room", "the street", "the hotel", "our floor", "the corridor", "the neighbourhood",
                 "our side of the building"],
        "pos": ["was ((really|so|lovely and)) quiet at night",
                "was ((silent|peaceful|calm)) despite being central",
                "((stayed|was)) ((hushed|silent|calm)) ((all night|after ten|even at weekends))",
                "let us sleep ((through|soundly|deeply)) ((with the window open|till late|every night))"],
        "neg": ["was ((so|incredibly|unbearably)) noisy", "shook with {noise} ((until 2am|all night|from six))",
                "echoed with {noise} ((every night|from dawn|all weekend))",
                "((rang|thumped|buzzed)) with {noise} ((past midnight|at all hours|until dawn))"],
    },
    "view": {
        "subj": ["the view", "the view from the balcony", "the rooftop", "the outlook from our window",
                 "the terrace view"],
        "pos": ["was ((stunning|breathtaking|worth every penny|unreal))",
                "looked straight out over {landmark}",
                "((took in|swept across|reached right over)) {landmark} ((at sunrise|at sunset|all day))",
                "((made|became)) ((breakfast|every morning|our evenings)) ((special|magical|unforgettable))"],
        "neg": ["looked ((straight at scaffolding|onto a car park|at a wall))",
                "was ((nothing like the photos|blocked by a crane))",
                "was ((of|onto|straight at)) ((the bins|an office block|a fire escape|a building site))"],
    },
    "pool": {
        "subj": ["the pool", "the spa", "the gym", "the sauna", "the pool area", "the hot tub",
                 "the steam room"],
        "pos": ["was ((gorgeous|heated|never busy|perfect for the kids))",
                "was a ((real treat|lovely surprise|highlight))",
                "((stayed|was)) ((warm|clean|quiet)) ((all day|in the evenings|even at weekends)), ((perfect|ideal|great)) after {activity}"],
        "neg": ["was ((closed|freezing|dirty|packed)) ((the whole stay|every afternoon|when we visited))",
                "was ((tiny|tired|a cupboard))",
                "((had|needed)) ((broken loungers|cloudy water|no towels|nobody around)) ((all week|every day|when we went))"],
    },
    "value": {
        "subj": ["the price", "the rate", "the room rate", "the rate we got", "what we paid",
                 "the price we paid"],
        "pos": ["was ((great|excellent|fair)) value",
                "was ((a steal|very reasonable|cheaper than the chains)) for {area}",
                "((included|threw in|came with)) ((breakfast|parking|a late checkout|a bottle of wine)) at no extra cost",
                "was ((half|a fraction of)) what ((places nearby|the big chains|similar hotels)) charge"],
        "neg": ["was ((a rip-off|overpriced|steep)) for what you get",
                "didn't include ((the city tax|parking|breakfast|wifi))",
                "((crept up|kept growing)) with ((extras|fees|surcharges)) for ((towels|the safe|the pool|wifi))"],
    },
    "wifi": {
        "subj": ["the wifi", "the internet"],
        "pos": ["was ((fast|reliable|free|solid))",
                "handled ((video calls|streaming|a full day of work)) fine",
                "((worked|held up)) ((everywhere|in every corner|even by the pool)) without ((a password|a hitch|dropping))"],
        "neg": ["((kept dropping|barely worked|cost extra))", "didn't reach ((our room|the {ordinal} floor))",
                "((dropped|cut out)) ((every few minutes|during every call|whenever it rained))"],
    },
    "parking": {
        "subj": ["parking", "the car park", "the garage"],
        "pos": ["was ((easy|free|secure|right outside))", "was ((a relief|a bonus)) in {area}",
                "((had|offered)) ((plenty of|reserved|covered)) spaces ((and a charger|right by the door|for free))"],
        "neg": ["cost ((a fortune|extra|far too much))", "was ((full|a nightmare|miles away))",
                "((meant|involved)) ((a ten-minute walk|circling for ages|a tiny space)) ((every evening|with our bags|in the rain))"],
    },
    "dinner": {
        "subj": ["the restaurant", "dinner in the hotel", "the bar", "the room service menu", "the kitchen",
                 "the dining room", "the terrace restaurant"],
        "pos": ["was ((excellent|superb|a real find|great value))", "did a {dish} ((to die for|we still talk about|better than anywhere in {area}))",
                "had ((a great wine list|live music on {weekday}s|a lovely terrace|a happy hour))",
                "((cooked|served|turned out)) ((a lovely|a brilliant|an excellent)) {dish} and ((a great|a decent|a lovely)) ((wine list|dessert|cheese board))",
                "((made|gave)) us ((a table|a corner|a candlelit table)) for {occasion} ((without being asked|at short notice))"],
        "neg": ["was ((overpriced|bland|empty|closed on {weekday}))",
                "served ((a tiny|a cold|an overcooked)) {dish} for a silly price",
                "((took|kept us waiting)) ((over an hour|ninety minutes|ages)) for a ((lukewarm|dry|tiny)) {dish}"],
    },
    "family": {
        "subj": ["the hotel", "this hotel", "the place"],
        "pos": ["was ((brilliant|great|lovely)) with {companion}",
                "made {companion} feel ((like VIPs|so welcome|at home))",
                "((kept|made)) {companion} ((busy|happy|entertained)) with ((a games room|a kids' club|pool games|a treasure hunt))"],
        "neg": ["wasn't set up for children at all", "made us feel unwelcome with {companion}",
                "had ((no|nothing for)) ((children|kids|toddlers)) and ((the staff|the other guests)) ((tutted|glared|complained)) at {companion}"],
    },
    "style": {
        "subj": ["the decor", "the building", "the lobby", "the whole place"],
        "pos": ["is ((gorgeous|so stylish|full of character|beautifully restored))",
                "has ((original tiles|a sweeping staircase|local artwork|a lovely library))",
                "((mixes|blends)) ((old and new|period features and modern comforts|local craft and clean lines)) ((beautifully|really well|cleverly))"],
        "neg": ["((is tired|feels unloved|needs updating|looks nothing like the photos))",
                "has ((peeling wallpaper|scuffed doors|dim corridors|a lift that kept breaking))",
                "((looked|felt)) ((tired|cheap|unloved)), with ((stained chairs|chipped paint|dusty fake plants))"],
    },
    "climate": {
        "subj": ["the air con", "the heating", "the temperature"],
        "pos": ["was ((spot on|easy to adjust|whisper quiet))",
                "kept the room ((cool|cosy|comfortable)) ((all night|in the heatwave|even in {month}))",
                "((worked|was)) ((perfectly|silently|beautifully)) ((through the heatwave|on the coldest nights|all stay))"],
        "neg": ["((didn't work|was stuck|rattled all night))",
                "left the room ((like a sauna|freezing|stuffy))",
                "((blasted|pumped out)) ((hot|cold)) air ((no matter what we set|all night|from the moment we arrived))"],
    },
}

_STAY_RULES: Dict[str, List[Rule]] = {
    "open_5": ["((Loved|Absolutely loved|Adored)) our stay[[ here]]!",
               "((Fantastic|Wonderful|Perfect|Magical)) ((stay|few days|week|weekend))[[ for {occasion}]].",
               "Stayed {n} nights ((for {occasion}|with {companion})) and ((loved every minute|can't fault it|didn't want to leave)).",
               "What a ((gem|find|lovely place|treat))!",
               "((Loved|Adored|Really enjoyed)) {hotel}[[ in {area}]]!",
               "((Highly|Would definitely|Can't)) recommend this ((hotel|place|little hotel)) ((enough|to anyone|)).",
               "Our ((second|third|fourth)) ((time|visit|stay)) here and ((still excellent|it was even better|it never disappoints)).",
               "Booked ((last minute|months ago|on a whim)) for {occasion} and ((so glad we did|it was perfect|what a find)).",
               "((Five stars|Ten out of ten|Full marks)) ((from us|from both of us|from {companion} too)).",
               "((Honestly|Genuinely)) one of the best hotels ((we've stayed in|in {area}|I've ever booked)).",
               "((Spent|Had)) {n} ((perfect|excellent|brilliant)) nights here ((in {month}|for {occasion}|with {companion}))[[ and want to go back already]].",
               "((Where do I start|What a place|Wow)) - ((this was|it was|they made it)) ((the perfect escape|an excellent break|a brilliant few days)).",
               "((Chose|Picked|Found)) {hotel} ((for {occasion}|on a recommendation|by chance)) and ((it exceeded every expectation|it was magic|we were blown away)).",
               "((An excellent|A brilliant|A perfect)) ((gem|treat|haven)) in {area}[[ - we were so lucky]]."],
    "open_4": ["((Really|Very)) ((nice|good|enjoyable|pleasant)) stay[[ for {occasion}]].",
               "Stayed {n} nights with {companion}, ((great|lovely|good)) overall.",
               "((Good|Great|Solid)) ((hotel|base|choice)) for {occasion}.",
               "{hotel} ((was|is)) a ((good|great|solid)) ((pick|choice|base)).",
               "((Lovely|Great|Pleasant)) {n}-night stay in {area}.",
               "((Nice|Good)) find ((on the app|through a friend|for the price)) in {area}.",
               "((Mostly|Almost)) ((perfect|faultless|great)) for {occasion}.",
               "((Great|Very good|Excellent)) ((few days|long weekend|week)) ((in {month}|with {companion}|in {area})).",
               "((Loved|Enjoyed|Had a great time on)) our {n} nights ((here|at {hotel})) - ((nearly perfect|a couple of small things|well worth it))."],
    "open_3": ["((It was|Overall)) ((OK|fine|average|alright)) for {n} nights.", "((Mixed|So-so)) ((stay|experience))[[ for {occasion}]].",
               "Stayed {n} nights with {companion}, ((some good|a few ups and downs|a bit hit and miss)).",
               "((Decent|OK)) base in {area}, but ((some issues|a few niggles|room for improvement)).",
               "((Three stars|3 stars|Middle of the road)) ((really|overall|for us)).",
               "((Average|Fine|OK)) ((stay|hotel|place)) in {area}[[ for {occasion}]], ((nothing more|no more no less|as expected)).",
               "((Some|A few)) ((highs|good bits)) and ((lows|bad bits)) over {n} nights in {month}."],
    "open_2": ["((Disappointing|Underwhelming)) ((stay|weekend|trip))[[ for {occasion}]].", "{hotel} ((didn't live up to|fell short of)) ((the photos|the reviews|its prices)).", "((Expected better|Not impressed)), especially ((for the price|at that price|for {area})).",
               "Stayed {n} nights ((for {occasion}|with {companion})) and ((it was a let down|we were disappointed|it fell short)).",
               "((Disappointing|Underwhelming|A let down)) for {occasion}, and ((the price|the reviews|the photos)) ((promised more|set us up for better|oversold it)).",
               "{n} disappointing nights in {month} that ((we'd rather forget|never got going|went wrong from check-in))."],
    "open_1": ["((Avoid|Steer clear|Never again))[[ - seriously]].",
               "((Worst|Most disappointing)) hotel ((we've stayed in|I've ever booked|in {area})).",
               "Do not book {hotel}.",
               "((Terrible|Awful|Dreadful|Shocking)) ((stay|experience|weekend))[[ for {occasion}]].",
               "Stayed {n} nights and ((left early|regretted every one|counted the hours)).",
               "((Absolutely|Utterly|Truly)) ((dreadful|awful|horrible)) ((from start to finish|from check-in onwards|for the price)).",
               "((Ruined|Spoiled|Wrecked)) {occasion} for us and {companion}. ((Awful|Dreadful|Horrible))."],
    "close_5": ["((We'll|We will)) ((definitely|absolutely|100%)) be back[[ next {season}]].",
                "((Can't wait to return|Already planning our next visit|Already looking at dates for next {season})).",
                "((Thank you|Thanks)) to everyone at the hotel!",
                "((Thank you|Thanks|Huge thanks)) to ((the whole team|{fname} and everyone|all the staff))!",
                "((Highly|Thoroughly|Wholeheartedly)) recommend[[ for {occasion}]].",
                "((See you next {season}|Until next {season}|Back soon)), ((we hope|for sure|with {companion}))!",
                "((Cannot|Can't|Couldn't)) ((recommend it highly enough|praise them enough|thank {fname} enough)).",
                "((Booking|Booked|Already booked)) ((again|for next {season}|our next stay)) ((before we'd even left|on the train home|the day we got back)) - ((excellent|brilliant|perfect)) stay."],
    "close_4": ["((Would|We'd|I'd)) ((stay again|happily come back|book again)).",
                "Would recommend for a ((city break|weekend away|work trip|family stay|short stay)).",
                "Overall a ((great|lovely|good|solid)) choice in {area}.",
                "((Four stars|4 stars|Nearly five stars)) ((from us|overall|easily)).",
                "((Small|Minor)) ((things|niggles)) aside, ((we'd go back|a great stay|really excellent)).",
                "((Great|Excellent|Perfect)) for ((a weekend|a few nights|{occasion})) in {area}[[ - just ask for a quiet room]]."],
    "close_3": ["((Fine|OK|Alright)) for a ((night or two|short stay|stopover)).", "Might ((try somewhere else|come back if the price is right|look around)) next time.",
                "((Not bad|Decent|Fine)), but nothing ((special|to write home about|memorable)).",
                "((OK|Fine)) if ((the price is right|you just need a bed|you're out all day)), but ((no more|that's it|I'd look around first))."],
    "close_2": ["((Won't|Wouldn't)) rush back[[ to {area}]].", "Expected ((better|more)) ((for the price|at that price|from the reviews)).",
                "((Disappointing|A let down|Underwhelming)) ((overall|sadly|for {occasion})).",
                "((Save your money|Don't waste your money)) and ((stay elsewhere|book somewhere else|find a better hotel)) in {area}."],
    "close_1": ["((Save your money|Steer clear|Book elsewhere|Avoid))[[ in {area}]].", "((Never again|Won't be returning|Not going back)).",
                "((Still waiting|Waiting two weeks|Three emails later, still waiting)) for a ((reply|refund|response)) to our complaint.",
                "((Reported|Complained|Wrote)) to ((head office|the booking site|the manager)) and ((heard nothing|got a form letter|am still waiting)). ((Dreadful|Awful)) all round."],
    "nit": ["Only ((downside|niggle|small gripe|minus)): {minor}.",
            "((Minor|Small|Tiny)) ((point|thing|quibble)): {minor}.",
            "If I'm ((picky|being fussy|nitpicking)), {minor}.",
            "((Worth knowing|One thing to know|Heads up)): {minor}.",
            "((Our|The)) only complaint ((is|was)) that {minor}.",
            "((One|A single|The only)) ((small|tiny)) ((thing|letdown|snag)): {minor}.",
            "((Bear in mind|Note|Just so you know)) {minor}."],
    "anecdote": ["We ((arrived|got in|rolled up)) ((late|early|mid-afternoon)) on {weekday} after {journey}.",
                 "((Booked|Got)) room {room_no} ((direct|through an app|with points|with a weekend deal)) for {n} nights.",
                 "Had dinner at ((a little place|a bistro|a family-run spot|a place the staff suggested)) {walk} away; the {dish} was ((amazing|so good|worth the trip|the best we had all week)).",
                 "We were in {area} for {occasion} and ((spent most days out|barely saw the room|used it as a base)).",
                 "We filled ((our days|most of the trip|the mornings)) with {activity}, then ((back for a nap|drinks on the terrace|a soak in the bath|dinner on {street} Street)).",
                 "((Highlight|Best bit)) of the trip was {activity}[[ - ask {fname} at the desk for directions]].",
                 "((Took|Brought)) {companion} ((for {occasion}|as a surprise|for the first time)) and ((they|we)) ((loved it|haven't stopped talking about it|want to go back)).",
                 "The ((cafe|bakery|deli|bar)) on {street} ((Street|Road|Lane)) does ((the best|amazing|cheap)) {snack}, ((well worth a visit|we went every day|ask for {fname})).",
                 "((Our flight was delayed|The train was late|We hit traffic|Our ferry was cancelled)), ((so|which meant)) we ((got in|arrived|turned up)) ((at|around|just before)) {time}[[ on {weekday}]], and {fname} ((had kept the kitchen open|left sandwiches in the room|waited up for us|still had our key ready)).",
                 "((Walked|Strolled|Ran|Cycled)) to {landmark} ((every morning|on the first day|at sunset|before breakfast)), ((about|roughly|barely)) ((ten|fifteen|twenty|five)) minutes ((along {street} Road|past the {snack} stalls|through the park|via {street} Lane)).",
                 "((Room|Ask for room|Avoid room)) {room_no}: it ((faces|looks over|backs onto)) ((the courtyard|{landmark}|{street} Street|the garden|the car park)).",
                 "((Two rooms|A family room|A double|A twin|The {ordinal}-floor suite)) for {n} nights in {month} ((was|felt)) ((fair|good value|a bargain|worth it)) ((all in|with breakfast|including parking)).",
                 "Spent {weekday} ((evening|afternoon)) at ((the {snack} place|a wine bar|a tiny cinema|a jazz bar)) on {street} ((Street|Road|Lane)) that {fname} ((suggested|recommended|swore by)).",
                 "((Drove|Came|Travelled)) up ((from the coast|on the sleeper|straight from work|with {companion})) and ((parked|checked in|dumped the bags)) by {time}.",
                 "Our ((first|second|last)) evening we ((walked down to|watched the sunset over|had a picnic by)) {landmark}[[ with {companion}]].",
                 "((Rained|Poured|Drizzled)) ((most of|half of|the whole of)) {weekday}, so we ((stayed in with a book|tried the spa|played cards in the lounge|ate in the hotel)).",
                 "We ((booked|chose|picked)) it ((for {occasion}|after a friend's tip|off the back of the reviews)) and ((stayed|spent)) {n} nights in {month}.",
                 "((Ate|Had lunch|Had supper)) at ((a fish shack|a hole-in-the-wall place|the café by {landmark}|a little wine bar)) where the {dish} ((was unforgettable|beat anything in the hotel|cost next to nothing)).",
                 "{companion} ((spent|wasted|lost)) ((hours|a whole afternoon|most mornings)) ((by the pool|on the balcony|in the library|at {landmark})) while I ((went for a run|caught up on work|explored {area})).",
                 "((Day two|The second day|On {weekday})) was all about {activity}, ((with|and then)) ((cocktails|a long bath|an early night|dinner on {street} Street)) to finish.",
                 "We ((checked out|left|headed off)) ((early|at dawn|before breakfast)) on {weekday} for ((the airport|the next leg of the trip|the train home)) and they ((packed us breakfast|called a taxi|waved us off)).",
                 "It was ((our first trip|the first holiday|the first proper break)) ((in ages|since the baby|in two years)), ((and we made the most of it|so we took it slowly|so every detail counted)).",
                 "Room {room_no} ((is|was)) on the {ordinal} floor, ((so ask for|worth asking for|we'd ask for)) ((one higher up|the corner rooms|a room facing {landmark})) if you can.",
                 "We ((did|managed|squeezed in)) {activity} and {activity2} ((in one day|over the weekend|before lunch on {weekday}))[[, which was ambitious]].",
                 "((Met|Bumped into)) ((a couple from the next room|other guests at the bar|a family at breakfast)) who ((recommended|swore by|took us to)) ((a tapas place|the night market|a hidden beach|a jazz bar)) on {street} ((Street|Road|Lane)).",
                 "((We'd|We had)) ((booked|reserved|paid for)) a ((double|twin|suite|family room)) for {n} nights ((through the hotel website|with a voucher|on a flash sale|as a gift from {companion})).",
                 "{fname} ((recommended|suggested|booked us into)) ((a restaurant|a little trattoria|a seafood spot|a rooftop bar)) ((up the hill|by {landmark}|round the corner)) - the {dish} was ((exceptional|perfect|unbelievably good)).",
                 "((Caught|Got)) the ((first|last|early)) ((train|bus|ferry)) ((out|back|in)) on {weekday} and ((still made it for|got back in time for|nearly missed)) ((breakfast|check-in|dinner)).",
                 "((Celebrated|Marked|Spent)) {occasion} there with {companion}; ((we'd go back|it suited us|it fitted the bill)) ((for that alone|for sure|in a heartbeat))."],
    "title_place": [" at {hotel}", " in {area}", " ((on|for)) {occasion}", " ((with|for)) {companion}",
                    " in {month}", ", {n} nights", " near {landmark}", " - thanks {fname}",
                    " ((after|despite)) {journey}", ", room {room_no}", " by {landmark}",
                    " for {n} nights in {month}", " - room {room_no}", " last {month}", " after {activity}",
                    " with {companion} for {occasion}", " ((this|last)) {month}", " on {weekday}",
                    " ((close to|near|by)) {landmark}", " - ask for {fname}", ", {ordinal} floor",
                    " in {area} for {occasion}", " ((with|and)) {activity} on the doorstep",
                    " - {n} nights well spent", " for a ((weekend|week|few nights)) of {activity}",
                    " ((after|before)) {occasion}", ", thanks to {fname} and the team",
                    " ((in|at)) {area}, {month}"],
    "month": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December"],
    "trip_pos": ["((Lovely|Perfect|Wonderful|Great)) stay at {hotel}",
                 "{hotel} ((never disappoints|was a gem|was perfect))",
                 "((Perfect|Lovely|Wonderful)) ((weekend|stay|base|week)) in {area}",
                 "Great base for exploring {area}", "((Perfect|Lovely)) for {occasion}",
                 "Our new favourite hotel in {area}",
                 "((Would|Will)) ((stay|be back)) again[[ next time we're in {area}]]",
                 "{n} lovely nights[[ in {area}]]", "((Dream|Perfect|Idyllic)) {occasion}",
                 "((Ideal|Perfect|Great)) for {activity}", "{n} nights of {activity}",
                 "((Gem|Hidden gem|Little gem)) ((near|by|close to)) {landmark}",
                 "((Back|Came back)) for ((a second|a third|another)) {season}",
                 "((Exactly|Just)) what we needed after {journey}",
                 "((Loved|Adored)) every minute of {occasion}",
                 "((Relaxing|Restful|Blissful)) {n} nights[[ in {month}]]",
                 "((Spoilt|Pampered|Treated like royalty)) for {occasion}",
                 "((Thanks|Thank you)) {fname} for ((a lovely|a perfect|a wonderful)) {occasion}",
                 "((Home from home|Like coming home|Our happy place)) in {area}",
                 "((Brilliant|Lovely|Fab)) {month} ((break|getaway|escape))",
                 "((Perfect|Ideal|Great)) base ((for|near)) {landmark}",
                 "((Everything|All)) we ((hoped for|wanted|needed)) and more",
                 "((Can't|Couldn't)) fault ((a thing|it|our stay))",
                 "((A|One)) ((treat|stay|trip)) to remember with {companion}"],
    "trip_neg": ["{hotel}? ((Never again|Avoid|No thanks))", "((Disappointing|Poor)) stay at {hotel}",
                 "((Not|Never)) again[[ in {area}]]", "((Ruined|Spoiled)) {occasion}",
                 "((Avoid|Book elsewhere)) in {area}", "Not what we ((paid for|expected))",
                 "((Spoilt|Ruined|Soured)) our {n} nights in {area}",
                 "((Wouldn't|Won't)) ((stay|book|return)) again",
                 "((Shame|Pity)) about ((the room|the service|the noise|the price))",
                 "((Not|Nothing like)) the photos",
                 "((Expected|Hoped for)) ((so much|far|much)) more for {occasion}",
                 "((Overpriced|Poor value)) for {area}",
                 "((Grim|Miserable|Dismal)) {month} ((stay|break|weekend))",
                 "((Stressful|Exhausting|Frustrating)) {n} nights",
                 "((Avoid|Skip|Don't book)) ((for|if you're here for)) {occasion}",
                 "((Wish|We wish)) we'd ((booked elsewhere|stayed home|read the reviews))",
                 "((Let down|Disappointed)) after {journey}",
                 "((Below|Well below|Far below)) ((par|expectations|average))"],
    "very": ["", "really ", "so ", "incredibly ", "genuinely ", "super "],
    "tadj_pos": ["amazing", "lovely", "wonderful", "fantastic", "superb", "excellent", "brilliant", "perfect",
                 "great", "fab", "faultless", "top-notch", "first-class", "outstanding", "terrific",
                 "impeccable", "exceptional", "fabulous", "marvellous", "splendid", "glorious", "dreamy",
                 "gorgeous", "stellar", "spot-on", "lovely little", "delightful", "beautiful", "flawless",
                 "cracking", "heavenly", "sublime"],
    "tadj_neg": ["awful", "terrible", "dreadful", "poor", "shocking", "appalling", "disappointing",
                 "horrible", "abysmal", "woeful", "lousy", "rubbish", "shoddy", "dire", "grim", "sub-par",
                 "mediocre", "unacceptable", "grotty", "miserable", "shabby", "laughable", "pitiful",
                 "rotten", "patchy"],
    "minor": ["the wifi was patchy", "breakfast finished at nine", "the lift was slow", "parking was pricey",
              "the pillows were a bit flat", "the room was a little warm",
              "the shower took a while to heat up", "housekeeping came quite early", "the bar shut at eleven",
              "the walls are a little thin", "there's no kettle in the room", "the gym is tiny",
              "the coffee machine was out of pods", "the stairs are steep with luggage",
              "the TV had three channels", "checkout is at ten", "the lift is tiny", "the hairdryer was weak",
              "towels were only changed on request", "the minibar was empty", "the safe was fiddly",
              "the kettle was hidden in a drawer", "the corridor carpet is tired", "the gym opens late",
              "the shower screen leaks a bit", "breakfast gets busy after nine",
              "the blinds let in a bit of light", "the walk up the hill is steep", "the pool shuts at seven",
              "the bath was a little small", "room service was slow on {weekday}",
              "the street gets busy on {weekday} nights", "the soundproofing could be better",
              "the plugs are all on one side of the bed", "the bar music was a little loud",
              "the reading lights were dim", "the lift was out for an afternoon",
              "the hairdryer is in a drawer"],
    "room_feature": ["a proper desk", "a coffee machine", "a walk-in wardrobe", "blackout blinds",
                     "a little balcony", "a sofa bed for the kids", "fresh milk in the fridge",
                     "a huge window over the square", "underfloor heating", "a record player",
                     "a free minibar", "fluffy robes", "a Smart TV", "USB sockets by the bed",
                     "an ironing board", "a window seat", "a reading lamp that actually works",
                     "a bottle of wine waiting", "handmade chocolates", "a fireplace", "high ceilings",
                     "original wooden floors", "a rain shower", "a kettle and good tea",
                     "a freestanding bath", "a Juliet balcony", "a little sofa by the window",
                     "a Bluetooth speaker", "a yoga mat", "a full-length mirror", "a mini fridge",
                     "a pod coffee machine", "a dressing gown each", "a writing desk with a view",
                     "a reading nook", "a velvet headboard", "an espresso machine", "good blackout curtains"],
    "room_fault": ["the carpet was stained", "the walls were paper thin", "it smelled of damp",
                   "the window wouldn't open", "the air con rattled all night", "the heating was stuck on",
                   "there was hair on the pillow", "the curtains didn't close", "the door lock was broken",
                   "the TV didn't work", "the fridge buzzed all night", "the paint was peeling",
                   "there were ants by the window", "the light flickered", "the sheets had a stain",
                   "the radiator was stone cold", "the mirror was cracked", "the shower curtain was mouldy",
                   "the minibar hummed", "the blind was stuck halfway", "the carpet was threadbare",
                   "there was a smell of drains", "the wardrobe door fell off",
                   "the socket by the bed didn't work", "there was a dead fly on the sill",
                   "the window rattled in the wind", "the bedside lamp was broken", "the chair was wobbly",
                   "the fan was broken", "the ceiling had a damp patch"],
    "bath_feature": ["a rainfall shower", "a deep bath", "great water pressure", "lovely toiletries",
                     "a heated towel rail", "fluffy towels", "double sinks", "a magnifying mirror",
                     "a separate tub", "underfloor heating", "big bottles of shampoo", "a waterfall shower",
                     "Aesop toiletries", "a bath big enough for two", "heated floors",
                     "a walk-in rain shower", "a window by the tub", "two basins", "plenty of shelf space",
                     "proper hand towels", "a bath with a view", "a deep soaking tub"],
    "bath_fault": ["mould in the shower", "a dripping tap", "hair in the plughole",
                   "no hot water in the morning", "a cracked toilet seat", "a broken extractor fan",
                   "grey towels", "a smell from the drain", "limescale everywhere",
                   "a shower door that wouldn't shut", "a toilet that ran all night",
                   "a sink that wouldn't drain", "black grout", "a missing plug", "a shower head hanging off",
                   "tiles coming off the wall", "a bath that leaked", "rusty taps",
                   "a toilet that barely flushed", "one thin towel"],
    "dirt": ["dust on every surface", "crumbs in the bed", "a sticky floor", "used cups left out",
             "hair in the shower", "a stained duvet", "the bin still full",
             "fingerprints all over the mirror", "cobwebs in the corners", "a mouldy window frame",
             "a used cotton bud under the bed", "sand in the sheets", "coffee rings on the desk",
             "a grubby kettle", "stains on the sofa", "a hair in the bath", "mould behind the curtain",
             "smears on the window", "a dusty lampshade", "crumbs on the chair"],
    "staff_deed": ["upgraded our room", "booked us a table at {restaurant}", "sorted a late checkout",
                   "gave us great tips for {area}", "left a card for our anniversary",
                   "went above and beyond", "found us a phone charger", "drew us a map of the old town",
                   "lent us an umbrella", "remembered how we take our coffee",
                   "carried our bags up four flights", "arranged a cake for {occasion}",
                   "got us tickets for the sold-out show", "kept our bags after checkout",
                   "found us a dog bowl", "fixed the heating in ten minutes", "booked us a boat trip",
                   "sent up a birthday cake", "printed our boarding passes", "got us a late dinner",
                   "sorted a cot without being asked"],
    "room_fault_short": ["broken heating", "noisy fan", "dripping tap", "stained carpet", "mouldy window", "missing towels"],
    "staff_fault": ["nobody apologised", "we waited ages to be served", "our complaint went nowhere",
                    "nothing was ever done", "we were told to put it in writing",
                    "they blamed the last guests", "the manager was never available", "nobody followed up",
                    "the manager shrugged", "we were made to feel like a nuisance",
                    "they just said sorry and walked off", "it took four calls to get an answer",
                    "nobody offered anything", "they claimed it was our fault",
                    "the night porter didn't speak to us", "they said nothing could be done",
                    "we had to chase it all week"],
    "food": ["fresh pastries", "eggs cooked to order", "great coffee", "local cheeses", "homemade granola",
             "smoked salmon", "pancakes with maple syrup", "a full English", "avocado on sourdough",
             "fresh fruit", "warm croissants", "shakshuka", "waffles", "Greek yoghurt and honey",
             "proper bacon", "an omelette station", "freshly squeezed juice", "banana bread", "dim sum",
             "masala dosa", "churros", "porridge with berries", "kedgeree", "bircher muesli", "eggs Benedict",
             "French toast", "halloumi and tomatoes", "miso soup", "congee", "pain au chocolat", "fresh figs",
             "cinnamon swirls", "smashed avocado", "blueberry muffins", "a waffle station", "local sausages",
             "manchego and quince", "croissants with apricot jam"],
    "food_fault": ["cold eggs", "stale bread", "instant coffee", "empty trays by nine", "rubbery bacon",
                   "a queue for the toaster", "plastic cutlery", "no fruit at all", "dirty tables",
                   "one broken coffee machine", "burnt toast", "watery coffee", "grey sausages",
                   "tinned fruit", "a broken toaster", "warm orange juice", "dry croissants", "no milk",
                   "cold beans", "sticky tables"],
    "noise": ["a nightclub across the road", "doors slamming", "the bar below", "traffic on the ring road",
              "a wedding party next door", "the lift shaft", "bins being emptied", "the air con unit outside",
              "church bells", "drunk guests in the corridor", "the tram line", "building work",
              "a karaoke bar", "bin lorries", "seagulls", "the breakfast room below", "a neighbour's TV",
              "a hen party"],
    "nearby": ["good restaurants", "a lovely park", "a market", "a great bakery", "the metro",
               "a supermarket", "lots of bars", "a brilliant coffee shop", "the tram stop",
               "a lovely bookshop", "a farmers' market", "a gelato place", "a park with a lake",
               "a cheap noodle bar", "a wine shop", "a little cinema", "a launderette", "a corner shop",
               "a great pub", "a fish and chip shop", "a lovely deli", "a taxi rank", "the bus stop",
               "a cash machine", "a pharmacy", "an ice cream parlour", "a farmers' café", "a bike hire place"],
    "walk": ["five minutes' walk", "a short stroll", "two stops on the metro", "a ten-minute walk",
             "a quick tram ride", "a few minutes on foot", "a short cab ride", "a two-minute walk",
             "a gentle stroll", "a twenty-minute walk", "one stop on the bus", "a quick cycle",
             "a stone's throw", "a short hop on the tram", "a lovely walk along the water",
             "a few hundred metres"],
    "journey": ["a long flight", "a six-hour drive", "a delayed train", "a red-eye", "a day of meetings",
                "two connecting flights", "a ferry crossing", "a long day at the conference",
                "an overnight bus", "a missed connection", "a ten-hour drive", "a stormy crossing",
                "a day of sightseeing", "a long hike", "an early flight", "a long train ride",
                "a night of no sleep", "a wedding the night before", "a cancelled flight",
                "four hours in traffic", "a long week at work", "a bumpy flight", "a two-day drive",
                "a festival weekend"],
    "restaurant": ["the best place in town", "a rooftop bar", "a tiny trattoria", "a seafood place",
                   "a local favourite", "a tapas bar", "a little seafood shack", "a family-run bistro",
                   "the place on the corner", "a wine bar up the hill", "a ramen counter",
                   "an old-school pizzeria", "a rooftop grill", "a farm-to-table spot",
                   "a steakhouse by the river", "a tiny tapas counter"],
    "weekday": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "time": ["11pm", "midnight", "2pm", "9am", "half ten", "7pm", "1am", "noon", "four", "10pm",
             "half eleven", "3am", "8am", "teatime", "lunchtime", "6pm", "half past nine",
             "quarter to midnight", "dawn"],
    "season": ["year", "summer", "spring", "winter", "time"],
    "snack": ["coffee", "pastries", "sandwiches", "gelato", "cocktails", "bagels", "empanadas", "dumplings",
              "cinnamon buns", "flat whites", "tacos", "craft beer", "churros", "pierogi", "pretzels",
              "bao buns", "oysters", "gelato sandwiches", "doughnuts", "kombucha", "samosas", "crepes"],
}

#: Where a stay is: what guests call the place, what is nearby, what they do
#: and what they eat. One per review, so its sights, outings and dinner agree
#: with each other. A review never names a city or a hotel: nothing links it
#: to one, so a name would contradict the hotel and city its stay was in.
_SETTINGS: Tuple[Dict[str, Tuple[str, ...]], ...] = (
    {"area": ("town", "the resort", "town", "the bay"),
     "landmark": ("the beach", "the promenade", "the marina", "the lighthouse", "the bay", "the boardwalk",
                  "the harbour wall", "the pier", "the fish market", "the rock pools", "the dunes", "the cliff path"),
     "activity": ("snorkelling off the rocks", "sunset walks along the promenade", "lazing on the beach",
                  "a boat trip round the bay", "paddleboarding", "swimming before breakfast",
                  "crabbing off the harbour wall", "a sailing lesson", "fish and chips on the sea wall",
                  "a kayak tour of the caves", "beach volleyball", "watching the surfers"),
     "dish": ("grilled sardines", "seafood platter", "fish tacos", "lobster roll", "paella", "octopus",
              "crab linguine", "ceviche", "squid ink risotto", "clam chowder", "grilled sea bass", "prawn curry",
              "mussels in cider", "salt cod fritters", "a whole grilled bream", "scallops with black pudding")},
    {"area": ("the city", "town", "the old town", "the centre"),
     "landmark": ("the old town", "the cathedral", "the main square", "the museum quarter", "the castle",
                  "the opera house", "the market hall", "the botanical gardens", "the city walls",
                  "the clock tower", "the art gallery", "the old bridge"),
     "activity": ("wandering the old town", "museum hopping", "a walking tour", "shopping on the high street",
                  "a food tour", "people-watching in the square", "a bike tour", "a ghost walk",
                  "a concert in the cathedral", "browsing the flea market", "a river cruise", "a cookery class"),
     "dish": ("steak frites", "tasting menu", "carbonara", "schnitzel", "ramen", "dim sum", "duck confit",
              "bibimbap", "moules frites", "pho", "cacio e pepe", "pierogi", "osso buco", "goulash soup",
              "a mezze platter", "truffle gnocchi")},
    {"area": ("the village", "the valley", "town", "the mountains"),
     "landmark": ("the ski lift", "the cable car", "the valley", "the summit trail", "the lake",
                  "the gondola", "the nursery slopes", "the glacier viewpoint", "the waterfall",
                  "the mountain hut", "the ice rink"),
     "activity": ("hiking up to the waterfall", "skiing until the lifts closed", "mountain biking",
                  "the cable car to the top", "snowshoeing", "a long walk round the lake",
                  "a sledging afternoon", "paragliding off the ridge", "a via ferrata", "cross-country skiing",
                  "a dip in the thermal baths", "a dog sled ride"),
     "dish": ("fondue", "venison stew", "raclette", "trout", "goulash", "rösti", "tartiflette", "dumpling soup",
              "wild mushroom pie", "apple strudel", "käsespätzle", "barley soup", "roast chamois", "Kaiserschmarrn")},
    {"area": ("the village", "the area", "the village", "the countryside"),
     "landmark": ("the village green", "the river", "the vineyards", "the old mill", "the abbey ruins",
                  "the church", "the stately home", "the canal", "the farm shop", "the walled garden",
                  "the duck pond"),
     "activity": ("cycling the country lanes", "a wine tasting", "long walks with the dog",
                  "a pub crawl through the villages", "kayaking down the river", "a farm shop trip",
                  "a canal boat ride", "picking strawberries", "a cider tasting", "a pottery workshop",
                  "a walk along the towpath", "an afternoon at the races"),
     "dish": ("Sunday roast", "lamb shank", "fish pie", "a ploughman's", "game pie", "risotto",
              "steak and ale pie", "beef Wellington", "local cheese board", "sticky toffee pudding",
              "pork belly", "a Scotch egg", "rabbit stew", "bread and butter pudding")},
    {"area": ("the city", "town", "the city", "downtown"),
     "landmark": ("the convention centre", "the financial district", "the station", "the stadium",
                  "the business park", "the airport", "the exhibition halls", "the arena",
                  "the tech campus", "the trade centre", "the university"),
     "activity": ("back-to-back meetings", "a trade show", "an early run along the river",
                  "a client dinner", "a match at the stadium", "a gig at the arena", "a team offsite",
                  "a two-day workshop", "an awards dinner", "a job interview", "a graduation ceremony",
                  "a hackathon"),
     "dish": ("burger", "sushi", "pad thai", "pizza", "steak", "curry", "poke bowl", "tacos", "katsu curry",
              "lobster mac and cheese", "a club sandwich", "a Caesar salad", "chicken shawarma", "a burrito bowl")},
    {"area": ("the island", "the resort", "the island", "the lagoon"),
     "landmark": ("the lagoon", "the reef", "the coconut grove", "the overwater bar", "the jetty",
                  "the turtle beach", "the palm-lined beach", "the dive centre", "the sandbank"),
     "activity": ("diving on the reef", "a sunset catamaran trip", "swimming with turtles",
                  "a seaplane ride", "yoga on the jetty", "a cooking class with the chef",
                  "a night snorkel", "island hopping", "a massage on the beach", "fishing off the jetty"),
     "dish": ("jerk chicken", "coconut curry", "grilled lobster", "tuna tartare", "fish curry", "poke",
              "mango sticky rice", "conch fritters", "a fresh coconut", "grilled mahi-mahi", "rum cake")},
    {"area": ("the desert", "the oasis", "the camp", "the valley"),
     "landmark": ("the dunes", "the oasis", "the canyon", "the old fort", "the camel stables",
                  "the stargazing deck", "the souk", "the palm grove"),
     "activity": ("a dune drive at dawn", "a camel trek", "stargazing after dinner", "sandboarding",
                  "a hot-air balloon flight", "a hike through the canyon", "haggling in the souk",
                  "a falconry show"),
     "dish": ("lamb tagine", "couscous", "mezze", "harira", "grilled kofta", "date pastries", "shakshuka",
              "chicken with preserved lemon", "a mint tea ceremony", "pastilla")},
    {"area": ("the lake", "the forest", "the area", "the national park"),
     "landmark": ("the lake", "the boathouse", "the forest trail", "the lookout", "the old boathouse",
                  "the island in the lake", "the trailhead", "the hot springs", "the swimming jetty"),
     "activity": ("canoeing at dawn", "wild swimming", "spotting elk", "a forest bathing walk",
                  "fishing from the dock", "a sauna and a cold plunge", "foraging for mushrooms",
                  "a lake cruise", "birdwatching from the hide", "a bonfire on the shore"),
     "dish": ("smoked trout", "venison burger", "wild mushroom risotto", "elk stew", "cinnamon buns",
              "crayfish", "lingonberry pancakes", "salmon cooked over the fire", "a cheese board",
              "blueberry pie")},
    {"area": ("the city", "the old quarter", "the city", "the waterfront"),
     "landmark": ("the night market", "the temple", "the river ferry", "the skyline bar", "the flower market",
                  "the old quarter", "the canal", "the food hall", "the harbour"),
     "activity": ("a street food crawl", "a tuk-tuk tour", "a temple visit at sunrise", "a night market crawl",
                  "a dumpling-making class", "a sky bar at sunset", "a boat along the canals",
                  "tailor shopping", "a foot massage", "a karaoke night"),
     "dish": ("pad see ew", "laksa", "banh mi", "xiao long bao", "green curry", "nasi goreng", "hotpot",
              "char kway teow", "tom yum", "satay skewers", "mango salad", "roti canai")},
    {"area": ("the countryside", "the estate", "the valley", "the hills"),
     "landmark": ("the vineyard", "the olive grove", "the hilltop village", "the winery", "the infinity pool",
                  "the lavender fields", "the old chapel", "the cypress avenue", "the farmhouse"),
     "activity": ("a vineyard tour", "an olive oil tasting", "a truffle hunt", "a long lunch in the garden",
                  "a pasta-making class", "a vintage car drive", "horse riding through the hills",
                  "a cheese farm visit", "a sunset aperitivo", "painting in the garden"),
     "dish": ("ribollita", "wild boar ragù", "pici with garlic", "bistecca", "burrata", "truffle tagliatelle",
              "porchetta", "panzanella", "lemon tart", "cantucci and vin santo", "pappardelle")},
)


_STAY_SLOTS: Dict[str, Tuple[str, ...]] = {
    "occasion": ("our anniversary", "a work trip", "a weekend away", "a family wedding", "a city break",
                 "my birthday", "a conference", "a long weekend", "our honeymoon", "a concert", "a stopover",
                 "a girls' trip", "half-term", "a hen do", "a graduation", "a football match", "a reunion",
                 "a christening", "a retirement trip", "my fortieth", "a babymoon", "a cycling holiday",
                 "a walking break", "a spa weekend", "a family get-together", "a stag do", "a gig",
                 "a marathon", "a wine trip", "a mini-moon"),
    "companion": ("my partner", "the kids", "my mum", "two friends", "my husband", "my wife", "the dog",
                  "colleagues", "my sister", "our toddler", "my dad", "the grandparents", "my best friend",
                  "the in-laws", "my brother", "our teenagers", "my daughter", "my son", "my colleague",
                  "my girlfriend", "my boyfriend", "the whole family", "my aunt", "two toddlers"),
    "n": ("two", "three", "four", "five", "seven", "2", "3", "4", "six"),
    "ordinal": ("second", "third", "fourth", "fifth", "sixth", "top", "first"),
}

#: Words the paraphraser would swap for ones that misread here: "a little
#: place" is not "a marginally place", a room that smells lovely does not
#: smell cute, a hotel's photos are not product photos, trying somewhere
#: else is not attempting it, and a delayed train is not a "behind schedule
#: train". They are kept
#: exactly as the grammar wrote them.
_KEEP_WORDS = ("a little", "little", "lovely", "nice", "recommend", "photos", "try", "delayed")

_ASPECT_KEYS = tuple(_ASPECTS)
_ASPECT_WEIGHTS = np.array([6, 2, 2, 2, 6, 2, 6, 4, 1, 1, 1, 1.5, 0.5, 0.5, 2, 1, 1, 0.5], dtype=float)
_ASPECT_WEIGHTS /= _ASPECT_WEIGHTS.sum()
_ASPECT_RE = [(k, re.compile(r"\b(" + "|".join(re.escape(str(w)) for w in a["words"]) + r")\b", re.I))
              for k, a in _ASPECTS.items()]


def _content_words(text: str) -> frozenset:
    """The words of four letters or more in ``text``, lowercased."""
    return frozenset(w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 3)
#: How a review refers to the hotel it is about.
_HOTEL_WORDS = ("this hotel", "the hotel", "this place")


def _stay_grammar(rng: np.random.Generator) -> Grammar:
    """The stay grammar: an aspect's sentence is a whole line, or twice as often a composed clause."""
    rules: Dict[str, List[Rule]] = dict(_STAY_RULES)
    for key, aspect in _ASPECTS.items():
        clauses = _CLAUSES[key]
        rules[f"{key}_subj"] = clauses["subj"]
        for part in ("pos", "neg"):
            rules[f"{key}_c{part}"] = clauses[part]
            lines = aspect[part]
            rules[f"{key}_{part}"] = lines + [(2.0 * len(lines), f"{{{key}_subj}} {{{key}_c{part}}}.")]
        nouns = _TITLE_NOUNS.get(key)
        for part, adjective in (("title_pos", "tadj_pos"), ("title_neg", "tadj_neg")):
            titles = list(aspect[part])
            if nouns:
                rules[f"{key}_tnoun"] = nouns
                rules[f"{key}_tnoun_is"] = [f"{n} {'were' if _plural(str(n)) else 'was'}" for n in nouns]
                titles += [(float(len(titles)), f"{{{adjective}}} {{{key}_tnoun}}"),
                           (len(titles) / 2.0, f"the {{{key}_tnoun_is}} {{{adjective}}}")]
            rules[f"{key}_{part}"] = titles
    return Grammar(rules, rng, capitalise=True)


def _plural(noun: str) -> bool:
    """Whether a title noun takes "were": "views were", "staff was"."""
    return noun.endswith("s") and not noun.endswith("ss")


#: What a title calls each aspect.
_TITLE_NOUNS: Dict[str, List[Rule]] = {
    "room": ["room", "rooms", "suite", "bedroom", "double", "twin room", "family room"], "bed": ["beds", "bed", "mattress"],
    "bathroom": ["bathroom", "shower", "en suite"], "clean": ["cleanliness", "housekeeping"],
    "staff": ["staff", "service", "team", "hosts", "reception", "hospitality", "front desk", "concierge"],
    "checkin": ["check-in", "welcome", "checkout"], "location": ["location", "setting", "position",
                                                                 "neighbourhood", "area"],
    "breakfast": ["breakfast", "breakfast buffet", "brunch", "morning spread", "cooked breakfast"], "view": ["views", "view", "sea view", "outlook"],
    "pool": ["pool", "spa"], "value": ["value", "price", "rate"], "dinner": ["restaurant", "bar", "dinner", "food", "cocktails", "dining"],
    "style": ["decor", "building", "interiors", "lobby"],
}


def _stay_slots(rng: np.random.Generator) -> Dict[str, str]:
    """One stay's own values: who, why, where and when."""
    from misata.vocab_seeds import FIRST_NAMES, STREET_NAMES
    slots = {k: v[int(rng.integers(len(v)))] for k, v in _STAY_SLOTS.items()}
    setting = _SETTINGS[int(rng.integers(len(_SETTINGS)))]
    slots.update({k: v[int(rng.integers(len(v)))] for k, v in setting.items() if k != "area"})
    first, second = rng.choice(len(setting["activity"]), size=2, replace=False)
    slots.update(activity=setting["activity"][int(first)], activity2=setting["activity"][int(second)])
    floor = int(rng.integers(1, 9))
    areas = setting["area"]
    slots.update(area=areas[int(rng.integers(len(areas)))],
                 fname=FIRST_NAMES[int(rng.integers(len(FIRST_NAMES)))],
                 street=STREET_NAMES[int(rng.integers(len(STREET_NAMES)))],
                 room_no=f"{floor}{int(rng.integers(1, 40)):02d}")
    slots["hotel"] = _HOTEL_WORDS[int(rng.integers(len(_HOTEL_WORDS)))]
    for pool in ("room_feature", "food", "bath_feature", "bath_fault", "dirt", "food_fault"):
        first, second = rng.choice(len(_STAY_RULES[pool]), size=2, replace=False)
        slots[pool] = str(_STAY_RULES[pool][int(first)])
        slots[f"{pool}2"] = str(_STAY_RULES[pool][int(second)])
    return slots


def _pick_aspects(rng: np.random.Generator, first: Optional[str], k: int) -> List[str]:
    """``k`` distinct aspects, ``first`` leading when given, the rest drawn by how often guests mention them."""
    chosen = [first] if first else []
    while len(chosen) < k:
        key = _ASPECT_KEYS[int(rng.choice(len(_ASPECT_KEYS), p=_ASPECT_WEIGHTS))]
        if key not in chosen:
            chosen.append(key)
    return chosen


def _title_aspect(title: str) -> Optional[str]:
    """The aspect a review title names first, if any."""
    hits = [(m.start(), key) for key, rx in _ASPECT_RE for m in [rx.search(title)] if m]
    return min(hits)[1] if hits else None


def lodging_review_titles(rng: np.random.Generator, size: int,
                          ratings: Optional[Sequence] = None) -> List[str]:
    """Review titles for a stay that name what the guest liked or did not."""
    g = _stay_grammar(rng)
    levels = MicrotextGenerator.normalize_ratings(ratings, size, rng)
    out: List[str] = []
    for level in levels:
        slots = _stay_slots(rng)
        first, other = _pick_aspects(rng, None, 2)
        if level >= 4:
            title = _joined(g, rng, slots, (f"{first}_title_pos", f"{other}_title_pos", "trip_pos"), " and ")
        elif level <= 2:
            title = _joined(g, rng, slots, (f"{first}_title_neg", f"{other}_title_neg", "trip_neg"), ", ")
        else:
            joint = (", ", " but ")[int(rng.integers(2))]
            title = (g.expand(f"{first}_title_pos", **slots) + joint
                     + _lower_first(g.expand(f"{other}_title_neg", **slots)))
        title = _tidy_title(title) + ("!" if rng.random() < 0.15 else "")
        out.append(title.lower() if rng.random() < 0.06 else title)
    return vary_keeping(out, [_KEEP_WORDS] * len(out), rng, "casual", rate=0.4, short=True)


def _joined(g: Grammar, rng: np.random.Generator, slots: Dict[str, str],
            symbols: Tuple[str, str, str], joint: str) -> str:
    """A one-sided title: the first aspect alone, with a second aspect, with the trip, or with the place."""
    first, other, trip = symbols
    title = g.expand(first, **slots)
    r = rng.random()
    if r < 0.35:
        return title + joint + _lower_first(g.expand(other, **slots))
    if r < 0.6:
        return title + " - " + _lower_first(g.expand(trip, **slots))
    if r < 0.85:
        return title + g.expand("title_place", **slots)
    return title


def lodging_reviews(rng: np.random.Generator, size: int, ratings: Optional[Sequence] = None,
                    titles: Optional[Sequence] = None) -> List[str]:
    """Stay reviews whose tone follows the rating and that open on the title's subject."""
    g = _stay_grammar(rng)
    levels = MicrotextGenerator.normalize_ratings(ratings, size, rng)
    out: List[str] = []
    for i, level in enumerate(levels):
        slots = _stay_slots(rng)
        title = str(_row_value(titles, i) or "")
        lead = _title_aspect(title)
        out.append(_stay_review(g, rng, int(level), _pick_aspects(rng, lead, 3), slots,
                                _content_words(title) if lead else frozenset()))
    out = vary_keeping(out, [_KEEP_WORDS] * len(out), rng, "stay", styles=False)
    return [re.sub(r" {2,}", " ", text) for text in out]


def _stay_review(g: Grammar, rng: np.random.Generator, level: int, aspects: List[str],
                 slots: Dict[str, str], title_words: frozenset = frozenset()) -> str:
    """One review at a star level, about the given aspects in order."""
    a, b, c = aspects
    def say(key: str, part: str) -> str:
        text = g.expand(f"{key}_{part}", **slots)
        # The leading aspect is the one the title names: its sentence picks
        # up a word of the title where a wording allows, so the body reads
        # as about its title.
        for _ in range(4 if key == a and title_words else 0):
            if _content_words(text) & title_words:
                break
            text = g.expand(f"{key}_{part}", **slots)
        return text
    third = rng.random() < 0.4
    if level >= 4:
        parts = [say(a, "pos"), say(b, "pos")] + ([say(c, "pos")] if third and level == 5 else [])
        parts = _joined_sentences(rng, parts, _ALONG)
        if level == 4 and rng.random() < 0.45:
            parts.append(g.expand("nit", **slots))
    elif level == 3:
        pair = [say(a, "pos"), say(b, "neg")]
        parts = _joined_sentences(rng, pair if rng.random() < 0.5 else pair[::-1], _AGAINST)
    else:
        parts = [say(a, "neg"), say(b, "neg")] + ([say(c, "neg")] if third and level == 1 else [])
        parts = _joined_sentences(rng, parts, _ALONG)
    p_open, p_close = _FRAME_RATES[level]
    return " ".join(_framed(g, rng, slots, str(level), parts, p_open, p_close))


#: Chance of an opening verdict and of a closing word, per star level.
_FRAME_RATES = {5: (0.6, 0.4), 4: (0.55, 0.3), 3: (0.5, 0.45), 2: (0.6, 0.4), 1: (0.75, 0.5)}
#: How two sentences of the same tone, or of opposite tones, run together.
_ALONG = (", and ", "; ", " - ", ", plus ", ", and honestly ")
_AGAINST = (", but ", ", although ", ", though ", ". That said, ", ". Sadly ")


def _joined_sentences(rng: np.random.Generator, parts: List[str],
                      joints: Sequence[str]) -> List[str]:
    """``parts`` with neighbouring sentences run into one at random, the way people write."""
    out = [parts[0]]
    for part in parts[1:]:
        if rng.random() < 0.4:
            joint = joints[int(rng.integers(len(joints)))]
            out[-1] = out[-1].rstrip(".!") + joint + _lower_first(part)
        else:
            out.append(part)
    return out


def _framed(g: Grammar, rng: np.random.Generator, slots: Dict[str, str], level: str,
            parts: List[str], p_open: float, p_close: float) -> List[str]:
    """``parts`` with an opening verdict, a closing word and sometimes a detail of the trip."""
    head = [g.expand(f"open_{level}", **slots)] if rng.random() < p_open else []
    tail = [g.expand(f"close_{level}", **slots)] if rng.random() < p_close else []
    if rng.random() < 0.7:
        parts = parts[:1] + [g.expand("anecdote", **slots)] + parts[1:]
    return head + parts + tail


def _lower_first(text: str) -> str:
    """``text`` with its first letter lowered, for a phrase joined after another.

    A name or a place keeps its capital: "Maria on the front desk" stays as written.
    """
    word = text.split(" ", 1)[0].rstrip(",.!")
    if word in _proper_nouns():
        return text
    return text[:1].lower() + text[1:]


def _tidy_title(title: str) -> str:
    """One spaced, capitalised title."""
    title = re.sub(r"\s+", " ", title).strip(" ,")
    return title[:1].upper() + title[1:]


# ---------------------------------------------------------------------------
# Social comments
# ---------------------------------------------------------------------------

_COMMENT_RULES: Dict[str, List[Rule]] = {
    "comment": [
        (6, "{reaction}"), (4, "{question}"), (3, "{tag}"), (4, "{story}"), (3, "{opinion}"),
        (2, "{cheer}"), (2, "{joke}"), (2, "{reaction}{sep}{question}"), (1, "{support}"),
        (1, "{emoji}{emoji2}"), (2, "{story}{sep}{reaction}"), (2, "{advice}"), (1, "{reaction} @{handle2}"),
    ],
    "reaction": [
        "((this is|honestly this is|ok this is|omg this is|wow this is|ngl this is)) ((so good|amazing|gorgeous|hilarious|wild|everything|so cute|unreal|beautiful|perfect|{adj})){end}",
        "((obsessed with|in love with|can't stop looking at|living for|screenshotting)) ((this|the colours|the vibe|that light|your style|this view|the little details|the {thing})){end}",
        "((love|loving|need|want)) ((this|the {thing}|these|this energy|this for {person})){end}",
        "((the {thing}|that {thing}|your {thing})) ((though|tho|!!|is so {adj}|looks {adj}|is goals|is giving {vibe})){end}",
        "((stunning|gorgeous|iconic|incredible|so wholesome|chef's kiss|absolute goals|beautiful shot|{adj})){end}",
        "((never|not)) ((seen|tried)) ((anything like|something like)) this before{end}",
        "((best|favourite|cutest)) ((post|photo|thing)) ((I've seen all week|on my feed today|in ages|since {month})){end}",
        "((that|the)) {thing} in the ((background|corner|second pic|last slide)) ((is so {adj}|tho|!!|made my day)){end}",
        "((this|you)) ((just|really)) made my ((day|week|{weekday})){end}",
        "((the way|how)) the light hits the {thing} ((is unreal|omg|tho|!!)){end}",
        "{fname} ((would|will)) ((love|lose it over|want)) this{end}",
        "((ok|right)) but the {thing} ((??|!!|is too {adj}|deserves its own post))",
        "((saving|screenshotting)) this ((for later|for my next trip|for {month}))",
        "sending this to ((my {person}|the group chat|my {person} right now))",
        "((I need|we need|give me)) ((this|that {thing}|the {thing})) ((in my life|immediately|asap|for {month})){end}",
    ],
    "question": [
        "((where|where exactly)) is this?? ((looks|it looks)) ((unreal|so peaceful|amazing|like a film set|{adj}))",
        "is this in {city}?", "what camera do you ((use|shoot on))?", "((recipe|link|details|source)) please!!",
        "how long did ((that|this)) take you?", "where did you get the {thing}?",
        "did you ((end up|finally)) ((going|buying|finishing|booking)) ((it|the other one|the trip))?",
        "((wait|hold on)), is that {fname}??", "how was {city}? ((thinking of going|going in {month}|never been))",
        "what's the name of the ((song|filter|place|cafe|font|plant))?", "((any|got any)) tips for a ((first timer|beginner|total newbie))?",
        "((when|how)) did you find time for this lol", "is the {thing} ((from {city}|vintage|handmade|new))?",
        "how much was the {thing} if you don't mind me asking?", "((did|does)) {fname} ((know|approve|have one too))? 😂",
        "((part two|part 2|more of this)) when??", "can you do one on {topic} next?",
        "((is|was)) it ((busy|expensive|worth it|cold|rainy)) in {month}?",
        "how ((did you|do you)) get the {thing} so {adj}?", "what ((brand|size|colour)) is the {thing}?",
        "((is|was)) that ((the|your)) {person}'s {thing}??",
    ],
    "tag": [
        "@{handle} ((we need to go here|this is so you|look at this|remember this?|this is us|we have to try this|for {month}??))",
        "@{handle} @{handle2} ((road trip?|next weekend??|booking it now|told you|{city} in {month}?))",
        "@{handle} ((literally you|your {thing} but better|sending you this every day until we go|the {thing} 😭))",
    ],
    "story": [
        "((I|we)) ((went|were)) ((there|here)) ((last summer|in {month}|for our anniversary|on a work trip|years ago|in {year})) and ((loved it|it rained the whole time|the food was unreal|never wanted to leave))",
        "((made|tried|bought)) ((this|the same {thing}|one)) ((last week|yesterday|after your last post|on {weekday})) and ((it was a hit|my kids loved it|no regrets|it changed my life lol))",
        "((my|our)) {person} ((has the same|just got a|would love this|literally owns this)) {thing}",
        "((this reminds me|reminds me)) of ((my nan's house|growing up in {city}|our trip to {city}|my first job|summers in {city}))",
        "((been|I've been)) ((following|doing|trying)) this for ((years|months|a while|{n} weeks)) ((and it works|and still learning|no complaints|and never looked back))",
        "((saw|spotted)) this ((at a market in {city}|in a shop on {street} Street|on holiday)) and ((regret not buying it|went back for two|still think about it))",
        "((did|tried)) the {topic} thing ((for {n} weeks|all of {month}|last year)) and ((honestly yes|it actually helped|my {person} noticed))",
        "((we|I)) ((stayed|lived|studied)) ((near|in|just outside)) {city} for ((a year|two years|a summer)) and ((miss it every day|this brings it all back|never found anything like it))",
        "((my|our)) {person} ((made|baked|built|painted)) ((one|something similar|this exact {thing})) ((for my birthday|last {month}|at school))",
    ],
    "opinion": [
        "((couldn't agree more|100% agree|so true|this is the truth|facts|said what needed saying)){end}",
        "((hard disagree|not sure about this one|respectfully, no|unpopular opinion but)) ((the original was better|it's overrated|it's not worth the hype|I prefer the old one|{city} does it better))",
        "((genuinely|honestly|actually)) ((useful|helpful|good advice)), ((saving this|thanks for sharing|bookmarked|sending to {person})){end}",
        "((nobody|no one)) talks about {topic} enough{end}",
        "((this|the {thing})) ((is underrated|deserves more likes|should be everywhere|needs its own account)){end}",
        "((the|this)) ((comments|replies)) ((are gold|are wholesome|have me crying)) 😂",
        "((the|this)) {thing} ((alone|by itself)) ((deserves an award|makes the post|is worth the follow))",
        "{city} ((really|honestly)) ((doesn't get enough credit|is underrated|is the best)){end}",
    ],
    "advice": [
        "((tip|pro tip|top tip)): ((go early|book ahead|ask for {fname}|try the {food}|skip the queue on {weekday}s))",
        "if you're ever in {city}, ((try|go to|don't miss)) ((the {food} place on {street} Street|the market on {weekday}s|the little bakery by the station))",
        "((try|add)) ((a pinch of salt|lemon|chilli flakes|a fried egg)) ((next time|on top)), ((game changer|trust me|you won't regret it))",
    ],
    "cheer": [
        "((congrats|congratulations|so proud of you|well deserved|yesss)) {fname}!!{emoji_end}",
        "((happy birthday|happy anniversary|good luck)) ((lovely|you two|{fname}|both of you))!{emoji_end}",
        "((you did it|look at you go|so happy for you|you smashed it))!!{emoji_end}",
        "((first|second|tenth|hundredth)) ((marathon|show|exhibition|week|year)) done, ((legend|icon|so proud))!{emoji_end}",
    ],
    "joke": [
        "((me|my bank account|my cat|my diet|my sleep schedule|my {person})) ((looking at this|after one coffee|on a Monday|reading this)){emoji_end}",
        "((not me|me)) ((watching this|reading this)) ((at 2am|for the fifth time|instead of working|on the train)){emoji_end}",
        "((the {thing} is sending me|I can't with the {thing}|whoever made the {thing}, thank you)){emoji_end}",
        "((plot twist|breaking news)): {fname} ((ate the {food}|lost the {thing}|is the one who posted this)){emoji_end}",
    ],
    "support": [
        "sending ((love|hugs|good vibes|strength)) ((your way|to you both|from {city}))[[ {heart}]]",
        "((thinking of you|here if you need anything|take care of yourself|proud of you for sharing this))[[ {heart}]]",
    ],
    "end": ["", "", "", "!", "!!", " {emoji}", " {emoji}{emoji2}", ".", " lol", " haha"],
    "sep": [". ", " - ", " ", "! ", " ✨ "],
    "heart": ["❤️", "💕", "🫶", "🙏", "💛"],
    "emoji_end": ["", " {emoji}", " {emoji}{emoji2}", "!"],
    "thing": ["outfit", "jacket", "colours", "lighting", "dog", "cake", "kitchen", "hair", "plants",
              "shoes", "setup", "view", "garden", "sunset", "playlist", "font", "rug", "bike", "pasta",
              "edit", "caption", "glasses", "art", "mug", "cat", "nails", "camera", "desk", "sourdough",
              "tattoo", "earrings", "sofa", "bookshelf", "lamp", "vase", "boots", "coat", "scarf", "van",
              "tent", "kayak", "skateboard", "guitar", "record player", "wallpaper", "tiles", "ceramics",
              "knitwear", "bouquet", "puppy", "kitten", "cocktail", "latte art", "brownies", "ramen",
              "balcony", "mural", "sketchbook", "mixtape", "car", "cabin", "treehouse"],
    "adj": ["dreamy", "cosy", "unreal", "stunning", "so calming", "elite", "adorable", "chaotic", "iconic",
            "majestic", "wholesome", "breathtaking", "moody", "cinematic", "perfect", "cute",
            "fire", "next level", "insane", "gorgeous", "mesmerising", "so satisfying"],
    "vibe": ["main character energy", "cottagecore", "old money", "90s", "Wes Anderson", "summer",
             "cosy autumn", "Nordic", "Parisian cafe", "dark academia", "beach town"],
    "topic": ["sleep", "burnout", "meal prep", "budgeting", "running", "journaling", "sourdough",
              "houseplants", "film photography", "slow travel", "learning Spanish", "decluttering",
              "therapy", "cold showers", "walking meetings", "reading more", "gardening"],
    "food": ["tacos", "dumplings", "croissants", "ramen", "pizza", "gelato", "pho", "curry", "brownies",
             "bagels", "pastel de nata", "cinnamon rolls", "falafel", "sushi", "churros"],
    "person": ["mum", "sister", "brother", "flatmate", "dad", "best friend", "boyfriend", "girlfriend",
               "grandma", "partner", "neighbour", "kid", "boss", "nan", "cousin"],
    "emoji": ["😍", "😂", "🔥", "❤️", "👏", "🙌", "😭", "✨", "💯", "🥹", "👀", "🤣", "💕", "😮", "🫶",
              "🌸", "☕", "🌊", "🎉", "🙏"],
    "emoji2": ["😍", "😂", "🔥", "❤️", "👏", "🙌", "😭", "✨", "💯", "🥹"],
    "month": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December"],
    "weekday": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "year": ["2019", "2021", "2022", "2023", "uni", "lockdown"],
    "n": ["2", "3", "4", "6", "8", "10", "12"],
}


def social_comments(rng: np.random.Generator, size: int) -> List[str]:
    """Comments under a post: reactions, questions, tags, stories and opinions."""
    from misata.vocab_seeds import FIRST_NAMES, STREET_NAMES
    g = Grammar(_COMMENT_RULES, rng)
    cities = _cities()
    out: List[str] = []
    for _ in range(size):
        names = rng.integers(len(FIRST_NAMES), size=2)
        fname = FIRST_NAMES[int(names[0])]
        text = g.expand("comment", fname=fname, city=cities[int(rng.integers(len(cities)))],
                        street=STREET_NAMES[int(rng.integers(len(STREET_NAMES)))],
                        handle=_handle(rng, fname), handle2=_handle(rng, FIRST_NAMES[int(names[1])]))
        text = re.sub(r"([!?.])[.,!]? (?=\S)", r"\1 ", re.sub(r"\s+", " ", text).strip())
        text = _casual(text, rng)
        if rng.random() < 0.45:
            text = text[:1].upper() + text[1:]
        out.append(text)
    return out


#: Shorthand people type in comments, each with its full spelling.
_SHORTHAND = ((re.compile(r"\byou\b"), "u"), (re.compile(r"\bplease\b"), "pls"),
              (re.compile(r"\bthough\b"), "tho"), (re.compile(r"\bbecause\b"), "bc"),
              (re.compile(r"\bare\b"), "r"), (re.compile(r"\bto be honest\b"), "tbh"),
              (re.compile(r"\bso\b"), "sooo"),
              (re.compile(r"\blove\b"), "loveee"), (re.compile(r"\bomg\b"), "omggg"))


def _casual(text: str, rng: np.random.Generator) -> str:
    """How a comment gets typed: shorthand, a stretched word, a slip of the thumb."""
    from misata.paraphrase import _typo
    for pattern, short in _SHORTHAND:
        if rng.random() < 0.25:
            text = pattern.sub(short, text, count=1)
    if rng.random() < 0.15:
        words = text.split(" ")
        long_words = [i for i, w in enumerate(words) if len(w) >= 6 and w.isalpha() and w.islower()]
        if long_words:
            i = long_words[int(rng.integers(len(long_words)))]
            words[i] = _typo(words[i], rng)
            text = " ".join(words)
    return text


def _handle(rng: np.random.Generator, fname: str) -> str:
    """A social handle made from a first name."""
    base = re.sub(r"[^a-z]", "", fname.lower())
    style = int(rng.integers(4))
    if style == 0:
        return base
    if style == 1:
        return f"{base}{int(rng.integers(1, 99))}"
    if style == 2:
        return f"{base}_{'xyz'[int(rng.integers(3))]}"
    return f"its{base}"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _row_value(values: Optional[Sequence], i: int) -> Optional[str]:
    """The row's own value from a context column, or None when it has none."""
    if values is None or i >= len(values):
        return None
    v = values[i]
    if v is None or (isinstance(v, float) and v != v):
        return None
    text = str(v).strip()
    return text if text and text.lower() not in ("nan", "none") else None


_CITY_POOL: List[str] = []
_PROPER: set = set()


def _proper_nouns() -> set:
    """First names, cities and street names: words that keep their capital mid-sentence."""
    if not _PROPER:
        from misata.vocab_seeds import FIRST_NAMES, STREET_NAMES
        _PROPER.update(FIRST_NAMES, STREET_NAMES, (c.split(" ")[0] for c in _cities()))
        _PROPER.update(("I", "I'm", "I've"))
        _PROPER.discard("The")
    return _PROPER


def _cities() -> List[str]:
    """Every city the vocabulary knows, loaded once."""
    if not _CITY_POOL:
        from misata.vocab_seeds import CITIES_BY_COUNTRY
        _CITY_POOL.extend(c for cs in CITIES_BY_COUNTRY.values() for c in cs)
    return _CITY_POOL
