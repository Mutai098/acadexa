"""Country-localized, level-specific Acadexa task catalogue seed data.

Each task title receives exactly three answerable subject questions.  Questions
are shared across countries for a subject/level, while titles are localized to
the selected country and question sets differ by education level.
"""
from __future__ import annotations

LEVELS = ("Secondary / High School", "College / Diploma", "Undergraduate")

SUBJECTS_BY_LEVEL = {
    "Secondary / High School": [
        "Mathematics", "English Language", "Biology", "Chemistry", "Physics",
        "Geography", "History", "Computer Science", "Information Technology",
        "Business Studies", "Agriculture", "Literature", "Environmental Science",
    ],
    "College / Diploma": [
        "Accounting", "Business Studies", "Computer Science", "Information Technology",
        "Marketing", "Project Management", "Public Health", "Statistics", "Education",
        "Economics", "Supply Chain Management", "Mathematics", "English Language",
        "Biology", "Chemistry", "Physics",
    ],
    "Undergraduate": [
        "Accounting", "Agriculture", "Biology", "Business Studies", "Chemistry",
        "Computer Science", "Economics", "Education", "English Language",
        "Environmental Science", "Geography", "History", "Information Technology",
        "Literature", "Marketing", "Mathematics", "Physics", "Psychology",
        "Public Health", "Project Management", "Research Methods", "Sociology",
        "Statistics", "Supply Chain Management",
    ],
}

# Seven distinct country-tagged titles for every subject.  The country suffix
# makes the saved task title specific to the client's selected country.
TITLE_TOPICS = {
    "Mathematics": ["Linear Equations and Graphs", "Geometry and Measurement", "Ratio and Proportion", "Probability and Data", "Functions and Patterns", "Percentages and Financial Maths", "Algebraic Problem Solving"],
    "English Language": ["Reading Comprehension", "Grammar and Sentence Structure", "Formal Letter Writing", "Argumentative Writing", "Summary and Note Making", "Vocabulary in Context", "Speech and Presentation Skills"],
    "Biology": ["Cell Biology and Microscopy", "Human Body Systems", "Genetics and Inheritance", "Ecology and Food Webs", "Plant Structure and Transport", "Reproduction and Development", "Disease Prevention and Immunity"],
    "Chemistry": ["Atomic Structure and Periodic Table", "Chemical Bonding", "Acids Bases and Salts", "Balancing Chemical Equations", "Moles and Chemical Calculations", "Rates of Reaction", "Separation and Laboratory Methods"],
    "Physics": ["Motion and Forces", "Work Energy and Power", "Electric Circuits", "Waves Sound and Light", "Heat and Temperature", "Pressure and Fluids", "Magnetism and Electromagnetism"],
    "Geography": ["Population Distribution", "Weather and Climate", "Rivers and Drainage Basins", "Urban Growth and Settlement", "Agriculture and Land Use", "Natural Hazards", "Map Reading and Scale"],
    "History": ["Independence and Nation Building", "Trade and Early Civilizations", "Colonial Administration", "Constitutional Development", "Conflict and Peacebuilding", "Industrial and Social Change", "Historical Sources and Evidence"],
    "Computer Science": ["Algorithms and Flowcharts", "Programming Fundamentals", "Data Structures", "Database Design", "Cybersecurity Fundamentals", "Operating Systems", "Software Testing and Debugging"],
    "Information Technology": ["Computer Hardware and Networks", "Office Applications and Data", "Web Technologies", "Network Security", "Cloud Computing", "Information Systems", "Digital Citizenship"],
    "Business Studies": ["Business Ownership and Organisation", "Marketing and Customer Needs", "Business Finance", "Operations and Productivity", "Entrepreneurship", "Human Resource Management", "Business Ethics and Sustainability"],
    "Agriculture": ["Soil Management and Fertility", "Crop Production", "Livestock Management", "Irrigation and Water Use", "Pest and Disease Control", "Agricultural Marketing", "Climate-Smart Farming"],
    "Literature": ["Character and Characterisation", "Plot and Narrative Structure", "Themes and Conflict", "Poetry and Figurative Language", "Drama and Dialogue", "Setting and Atmosphere", "Literary Comparison"],
    "Environmental Science": ["Water Quality and Conservation", "Waste Management", "Biodiversity Conservation", "Air Pollution", "Climate Change", "Renewable Energy", "Environmental Impact Assessment"],
    "Accounting": ["Journal Entries and Ledgers", "Trial Balance and Adjustments", "Income Statement", "Statement of Financial Position", "Bank Reconciliation", "Depreciation and Asset Disposal", "Cash Flow Analysis"],
    "Marketing": ["Market Segmentation", "Consumer Behaviour", "Product Positioning", "Pricing Strategy", "Digital Marketing", "Promotion and Advertising", "Marketing Research"],
    "Project Management": ["Project Scope and Objectives", "Work Breakdown Structure", "Scheduling and Critical Path", "Project Cost Control", "Risk Management", "Stakeholder Communication", "Project Evaluation"],
    "Public Health": ["Disease Surveillance", "Community Health Promotion", "Vaccination Programmes", "Maternal and Child Health", "Epidemiology Measures", "Sanitation and Safe Water", "Health Policy and Access"],
    "Statistics": ["Descriptive Statistics", "Probability Distributions", "Sampling and Survey Design", "Hypothesis Testing", "Correlation and Regression", "Time Series Analysis", "Statistical Data Interpretation"],
    "Education": ["Lesson Planning", "Learning Theories", "Classroom Assessment", "Inclusive Education", "Classroom Management", "Curriculum Design", "Educational Technology"],
    "Economics": ["Supply Demand and Equilibrium", "Elasticity", "Inflation and Unemployment", "Market Structures", "Fiscal and Monetary Policy", "International Trade", "Economic Growth"],
    "Supply Chain Management": ["Inventory Control", "Procurement and Tendering", "Warehouse Operations", "Transport and Distribution", "Supplier Evaluation", "Demand Forecasting", "Supply Chain Risk"],
    "Psychology": ["Learning and Memory", "Cognitive Development", "Motivation and Emotion", "Social Influence", "Research Ethics", "Personality Theories", "Stress and Coping"],
    "Research Methods": ["Research Questions and Objectives", "Literature Review", "Research Design", "Sampling Methods", "Data Collection Instruments", "Validity and Reliability", "Research Ethics"],
    "Sociology": ["Socialisation and Identity", "Culture and Social Norms", "Family and Society", "Social Stratification", "Education and Inequality", "Urbanisation", "Social Change"],
}

# Three direct, answerable questions per subject and level.  The questions do
# not ask learners to write a generic assignment; each names a concrete task.
Q = {
"Mathematics": {
"Secondary / High School": ["Solve 3x - 7 = 20 and show each algebraic step.", "A rectangular field is 18 m long and 12 m wide. Calculate its area and perimeter.", "A bag contains 5 red, 3 blue and 2 green counters. What is the probability of selecting a blue counter?"],
"College / Diploma": ["Solve the simultaneous equations 2x + 3y = 13 and x - y = 1.", "A machine costing KSh 240,000 depreciates by 15% per year on a reducing-balance basis. Calculate its value after two years.", "Differentiate y = 4x³ - 5x² + 2x - 7 with respect to x."],
"Undergraduate": ["Find the eigenvalues of the matrix [[4, 1], [2, 3]].", "Evaluate the definite integral of (3x² + 2x) from x = 0 to x = 2.", "Use the method of Lagrange multipliers to find the stationary point of f(x,y)=xy subject to x+y=10."],
},
"English Language": {
"Secondary / High School": ["Change this sentence to passive voice: 'The committee approved the proposal yesterday.'", "Identify the subject, verb and object in: 'The students completed the experiment carefully.'", "Write a 120-word paragraph arguing whether school uniforms should be compulsory."],
"College / Diploma": ["Edit this sentence for grammar and punctuation: 'Although the report was complete it were submitted late.'", "Write a formal email requesting an extension for a college research report, using an appropriate subject line and closing.", "Summarise the difference between a thesis statement and a topic sentence, giving one example of each."],
"Undergraduate": ["Analyse how tone and audience should influence the language used in an academic policy brief.", "Rewrite the following claim as a precise, arguable thesis: 'Technology has many effects on education.'", "Identify three common forms of plagiarism and explain how correct paraphrasing and citation prevent them."],
},
"Biology": {
"Secondary / High School": ["Describe the functions of the nucleus, cell membrane and mitochondrion in an animal cell.", "Explain how water moves from the soil into a plant root hair cell by osmosis.", "Construct a genetic cross between two heterozygous tall pea plants (Tt × Tt) and state the expected genotype ratio."],
"College / Diploma": ["Explain the stages of mitosis and identify the stage at which chromosomes line up at the cell equator.", "Describe how insulin regulates blood glucose concentration after a carbohydrate-rich meal.", "A population has 36 individuals with a recessive phenotype out of 100. Under Hardy–Weinberg assumptions, estimate the recessive allele frequency."],
"Undergraduate": ["Explain how a mutation in a tumour-suppressor gene can contribute to uncontrolled cell division.", "Compare innate and adaptive immune responses, including the roles of macrophages and memory lymphocytes.", "Interpret how habitat fragmentation can reduce gene flow and increase extinction risk in a small wildlife population."],
},
"Chemistry": {
"Secondary / High School": ["Write the balanced chemical equation for the reaction between hydrochloric acid and sodium hydroxide.", "Calculate the relative formula mass of calcium carbonate (CaCO₃).", "Explain why magnesium reacts faster with dilute hydrochloric acid when it is powdered rather than in a single strip."],
"College / Diploma": ["Calculate the number of moles in 9.8 g of sulfuric acid (H₂SO₄; Mr = 98).", "Explain how a buffer solution resists a change in pH when a small amount of acid is added.", "Use collision theory to explain how increasing temperature affects the rate of a chemical reaction."],
"Undergraduate": ["Use molecular orbital theory to explain the bond order and magnetic behaviour of O₂.", "Calculate the pH of a 0.010 mol L⁻¹ solution of a strong monoprotic acid.", "Explain how the equilibrium constant changes, or remains unchanged, when temperature is varied for an exothermic reaction."],
},
"Physics": {
"Secondary / High School": ["A car accelerates uniformly from 5 m/s to 25 m/s in 4 seconds. Calculate its acceleration.", "A 12 V battery is connected to a 4 Ω resistor. Calculate the current using Ohm's law.", "State two differences between transverse and longitudinal waves and give one example of each."],
"College / Diploma": ["A 2 kg object is lifted vertically through 5 m. Calculate the gain in gravitational potential energy using g = 9.8 m/s².", "Two resistors of 6 Ω and 3 Ω are connected in parallel. Calculate their equivalent resistance.", "A sound wave has frequency 500 Hz and wavelength 0.68 m. Calculate its speed."],
"Undergraduate": ["A projectile is launched at 20 m/s at 30° above the horizontal. Calculate its time of flight and horizontal range, neglecting air resistance.", "Apply Kirchhoff's laws to determine the currents in a two-loop circuit with specified sources of 12 V and 6 V and resistors of 2 Ω, 4 Ω and 3 Ω.", "Derive the expression for the period of a simple pendulum for small oscillations and state the assumptions used."],
},
"Geography": {
"Secondary / High School": ["Using a map scale of 1:50,000, calculate the ground distance represented by 6 cm on the map.", "Give three physical factors that influence where people settle in a river valley.", "Explain two causes of soil erosion on cultivated slopes and describe one control measure for each."],
"College / Diploma": ["Calculate population density for a region with 2.4 million people occupying 30,000 km².", "Explain how urban heat-island effects develop and identify two ways a city can reduce them.", "Describe how river discharge changes from the upper course to the lower course of a drainage basin."],
"Undergraduate": ["Evaluate how migration data can be used to distinguish rural-to-urban migration from international migration.", "Explain how GIS overlay analysis can identify settlements exposed to flood risk.", "Assess the relationship between land-use change, catchment runoff and downstream flood magnitude."],
},
"History": {
"Secondary / High School": ["Identify two political and two economic reasons why African countries pursued independence after the Second World War.", "Explain the role of one independence movement in ending colonial rule in its country.", "Give two reasons why historians compare oral accounts with written primary sources."],
"College / Diploma": ["Compare the political strategies used by two African independence movements between 1945 and 1965.", "Explain how colonial taxation and labour policies affected rural communities in one territory.", "Assess the reliability of a government speech as a primary source for studying a political crisis."],
"Undergraduate": ["Evaluate how economic interests shaped the boundaries drawn during the partition of Africa.", "Compare competing historical interpretations of the causes of a selected post-independence conflict.", "Explain how historians can triangulate oral testimony, archival records and material evidence when sources disagree."],
},
"Computer Science": {
"Secondary / High School": ["Write pseudocode that finds the largest of three numbers entered by a user.", "Trace the values of x and total in a loop that adds all integers from 1 to 5.", "Explain the difference between a syntax error and a logic error, giving one example of each."],
"College / Diploma": ["Write a function that checks whether a supplied integer is prime and state its time complexity.", "Design a relational database table for student records with a primary key and three appropriate fields.", "Compare arrays and linked lists in terms of access time, insertion and memory use."],
"Undergraduate": ["Use Big-O notation to compare binary search and linear search, stating the conditions required for binary search.", "Design an algorithm to detect a cycle in a directed graph and explain its time complexity.", "Explain how database normalization to Third Normal Form reduces update, insertion and deletion anomalies."],
},
"Information Technology": {
"Secondary / High School": ["Name the function of a router, switch and modem in a small computer network.", "Explain two ways to protect a personal account from phishing and password theft.", "Describe the steps for creating a spreadsheet formula that totals values in cells B2 through B10."],
"College / Diploma": ["Plan a secure small-office network for 20 computers, identifying the roles of the router, switch and access point.", "Explain how multi-factor authentication reduces the risk of account compromise.", "Write an SQL query that lists customers whose total order value exceeds 10,000."],
"Undergraduate": ["Compare public, private and hybrid cloud deployment models for a hospital information system.", "Develop a threat model for an online student portal and identify three suitable security controls.", "Explain how an information system's availability, integrity and confidentiality can be measured and protected."],
},
"Business Studies": {
"Secondary / High School": ["Distinguish between a sole proprietorship and a partnership, giving one advantage of each.", "Explain how an increase in the price of a product may affect its demand.", "Prepare a simple cash budget from monthly cash receipts of 80,000 and payments of 65,000."],
"College / Diploma": ["A business sells 400 units at KSh 500 each. Variable cost is KSh 280 per unit and fixed costs are KSh 60,000. Calculate its profit.", "Explain how market segmentation can help a small retailer choose its target customers.", "Compare debt finance and equity finance for a growing small enterprise."],
"Undergraduate": ["Evaluate how a firm's competitive strategy can create a sustainable advantage in a market with low switching costs.", "Using contribution analysis, calculate the break-even output when fixed costs are 240,000 and contribution per unit is 800.", "Assess how corporate governance controls reduce agency problems between shareholders and managers."],
},
"Agriculture": {
"Secondary / High School": ["State three signs of nitrogen deficiency in a maize crop and one suitable corrective action.", "Explain why crop rotation can reduce the build-up of soil-borne pests and diseases.", "Describe two methods farmers can use to conserve water during a dry season."],
"College / Diploma": ["Calculate the plant population per hectare for maize planted at 75 cm by 25 cm spacing.", "Explain how integrated pest management combines cultural, biological and chemical control methods.", "Compare drip irrigation and sprinkler irrigation for a small vegetable farm."],
"Undergraduate": ["Design a crop rotation for a mixed farm that maintains soil nitrogen and interrupts cereal pest cycles.", "Evaluate the effects of prolonged drought on soil organic matter, crop yield and household farm income.", "Explain how a partial farm budget can be used to assess whether adopting improved seed is financially viable."],
},
"Literature": {
"Secondary / High School": ["Explain how the writer uses dialogue to reveal a character's attitude in a play you have studied.", "Identify the main conflict in a short story and explain how it influences the ending.", "Explain the effect of one metaphor and one simile in a poem you have read."],
"College / Diploma": ["Analyse how setting contributes to conflict and character development in a novel you have studied.", "Compare the speaker's attitude in two poems that address loss or change.", "Explain how dramatic irony shapes the audience's understanding of a key scene in a play."],
"Undergraduate": ["Apply a postcolonial reading to explain how power and identity are represented in a selected literary text.", "Compare the use of narrative voice and unreliable narration in two novels.", "Evaluate how historical context changes the interpretation of a selected poem or play."],
},
"Environmental Science": {
"Secondary / High School": ["Identify three sources of water pollution in a local river and describe one effect on aquatic life.", "Explain the difference between renewable and non-renewable energy, giving two examples of each.", "Describe how separating organic waste from plastics can improve waste management."],
"College / Diploma": ["Calculate the percentage reduction in waste when a facility reduces weekly waste from 800 kg to 560 kg.", "Explain how eutrophication develops in a lake and identify two ways to prevent it.", "Compare the environmental effects of a landfill and a controlled composting facility."],
"Undergraduate": ["Assess the environmental trade-offs of replacing a fossil-fuel power station with a utility-scale solar farm.", "Explain how an environmental impact assessment identifies, ranks and mitigates project impacts.", "Evaluate how biodiversity indicators can be used to monitor the ecological recovery of a degraded wetland."],
},
"Accounting": {
"College / Diploma": ["Record the journal entries for a business that purchases inventory on credit for KSh 45,000 and later pays the supplier.", "Prepare an adjusted trial balance after accounting for accrued wages of KSh 8,000 and prepaid rent of KSh 6,000.", "Calculate straight-line depreciation on equipment costing KSh 300,000 with a residual value of KSh 30,000 over nine years."],
"Undergraduate": ["Prepare an income statement from revenue of 1,200,000, cost of sales of 720,000, operating expenses of 260,000 and finance costs of 20,000.", "Explain how an allowance for expected credit losses affects receivables and profit under the relevant accounting standard.", "Analyse the operating, investing and financing sections of a statement of cash flows and classify three example transactions."],
},
"Marketing": {
"College / Diploma": ["Segment a market for a low-cost solar lantern using demographic, geographic and behavioural variables.", "Calculate the selling price after a 20% markup on a unit cost of KSh 1,500.", "Design three measurable objectives for a one-month social-media campaign promoting a new product."],
"Undergraduate": ["Use the STP framework to develop a positioning strategy for an affordable mobile banking service.", "Explain how perceived value and price elasticity should influence the pricing of a new consumer product.", "Design a survey question and sampling plan to measure customer satisfaction while reducing response bias."],
},
"Project Management": {
"College / Diploma": ["Create a five-activity work breakdown structure for launching a small retail website.", "A project has activities A(3 days), B(4 days after A), C(2 days after A), and D(5 days after both B and C). Calculate the critical path and project duration.", "Identify three risks in a community water project and propose a practical mitigation for each."],
"Undergraduate": ["Calculate schedule variance and cost variance where earned value is 180,000, planned value is 200,000 and actual cost is 210,000.", "Develop a stakeholder engagement strategy for a public transport infrastructure project with residents, operators and regulators.", "Evaluate how change control prevents uncontrolled scope expansion in a software implementation project."],
},
"Public Health": {
"College / Diploma": ["In a town of 20,000 people, 160 new cases of a disease occur in one year. Calculate the annual incidence per 1,000 people.", "Explain the difference between primary, secondary and tertiary prevention using examples from diabetes care.", "Identify three barriers to childhood immunisation and propose a community-level response to each."],
"Undergraduate": ["A cohort has 40 deaths among 2,000 diagnosed cases. Calculate the case-fatality proportion and interpret it.", "Explain how a case-control study can investigate an association between an exposure and a rare disease.", "Evaluate how social determinants such as housing, income and education influence maternal health outcomes."],
},
"Statistics": {
"College / Diploma": ["For the data set 4, 6, 6, 8, 11, calculate the mean, median, mode and range.", "A fair coin is tossed three times. Calculate the probability of obtaining exactly two heads.", "A sample has mean 52, standard deviation 8 and size 64. Calculate the standard error of the mean."],
"Undergraduate": ["A sample of 100 households has mean monthly expenditure of KSh 24,000 and standard deviation KSh 6,000. Construct a 95% confidence interval for the population mean using z = 1.96.", "State the null and alternative hypotheses for testing whether a new teaching method increases the mean examination score, and explain a p-value of 0.03 at the 5% significance level.", "Given paired observations of study hours and examination scores, explain how to interpret a Pearson correlation of r = 0.72 and why it does not establish causation."],
},
"Education": {
"College / Diploma": ["Write three measurable learning outcomes for a 40-minute lesson on fractions using observable action verbs.", "Compare formative and summative assessment and give one classroom example of each.", "Prepare a lesson sequence with an introduction, guided practice and assessment for teaching photosynthesis."],
"Undergraduate": ["Compare constructivist and behaviourist explanations of how learners acquire a new mathematical skill.", "Design a rubric with four criteria for assessing an undergraduate oral presentation.", "Explain how differentiated instruction can support learners with varied reading abilities in one classroom."],
},
"Economics": {
"College / Diploma": ["Given Qd = 100 - 2P and Qs = 20 + 2P, calculate the market equilibrium price and quantity.", "Calculate price elasticity of demand when price rises from 10 to 12 and quantity demanded falls from 100 to 80 using the midpoint method.", "Explain two ways a rise in the central bank policy rate can affect household borrowing and business investment."],
"Undergraduate": ["Use an AD-AS diagram to explain the short-run effects of an adverse supply shock on output and the price level.", "Evaluate the likely effects of a binding minimum wage on employment in a competitive labour market and under monopsony.", "Explain how comparative advantage determines gains from trade when two countries have different opportunity costs."],
},
"Supply Chain Management": {
"College / Diploma": ["Calculate the economic order quantity when annual demand is 12,000 units, ordering cost is KSh 500 and annual holding cost is KSh 20 per unit.", "Compare FIFO and weighted-average inventory valuation and calculate closing inventory for a simple three-purchase example.", "Identify four criteria for evaluating a supplier of temperature-sensitive medical products."],
"Undergraduate": ["Use a reorder-point model to calculate the trigger level when daily demand is 80 units, lead time is 6 days and safety stock is 150 units.", "Evaluate how supplier diversification can reduce disruption risk while affecting procurement cost and coordination.", "Explain how demand amplification creates the bullwhip effect and identify two ways to reduce it."],
},
"Psychology": {
"Undergraduate": ["Compare working memory and long-term memory, explaining how rehearsal can support transfer of information.", "Explain how classical conditioning differs from operant conditioning using one original example of each.", "Identify two ethical safeguards required when conducting a study involving human participants and psychological stress."],
},
"Research Methods": {
"Undergraduate": ["Turn the topic 'mobile phone use and study performance' into one measurable research question and two testable hypotheses.", "Compare stratified random sampling and convenience sampling in terms of representativeness and bias.", "Explain how Cronbach's alpha and test-retest reliability assess consistency in a questionnaire."],
},
"Sociology": {
"Undergraduate": ["Explain how family, school and peer groups contribute to the socialisation of adolescents.", "Use functionalist and conflict perspectives to explain differences in access to higher education.", "Distinguish between absolute and relative poverty and identify one indicator used to measure each."],
},
}

# Fill subjects that are offered at multiple levels with specific level sets.
# College-level prompts for the subjects listed only in the undergraduate set are
# intentionally not added; those subjects are not offered in the college list.


def build_country_catalog(country: str):
    country = (country or "").strip()
    if not country:
        return []
    rows = []
    for level, subjects in SUBJECTS_BY_LEVEL.items():
        for subject in subjects:
            questions_by_level = Q.get(subject, {})
            prompts = questions_by_level.get(level)
            if not prompts or len(prompts) != 3:
                # This is a guard against silently creating generic/unanswerable tasks.
                continue
            topics = TITLE_TOPICS[subject]
            for topic in topics:
                title = f"{subject}: {topic} — {country}"
                questions = [{"type": "long", "prompt": prompt, "required": True} for prompt in prompts]
                rows.append({
                    "country": country,
                    "education_level": level,
                    "subject": subject,
                    "title": title,
                    "description": f"{subject} questions for {level} learners, contextualised for {country}.",
                    "questions_json": questions,
                })
    return rows
