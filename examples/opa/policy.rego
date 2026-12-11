# Insurance quote policy: the hidden rules MIRROR has to discover.
# Written before any MIRROR run; it is the answer key for examples/opa/README.md.
package insurance

plan_factor := {"basic": 1, "plus": 1.3, "premium": 1.75}

smoker_factor := {"no": 1, "yes": 1.8}

# smoker is optional and defaults to "no"
smoker := object.get(input, "smoker", "no")

# age bands
age_factor := 1 if input.age < 30

age_factor := 1.4 if {
	input.age >= 30
	input.age < 50
}

age_factor := 2.1 if input.age >= 50

valid_age if {
	is_number(input.age)
	input.age >= 18
	input.age <= 75
}

valid_coverage if {
	is_number(input.coverage)
	input.coverage >= 10000
	input.coverage <= 1000000
}

reasons contains "age must be a number from 18 to 75" if not valid_age

reasons contains "coverage must be a number from 10000 to 1000000" if not valid_coverage

reasons contains "unknown plan" if not plan_factor[input.plan]

reasons contains "smoker must be yes or no" if not smoker_factor[smoker]

allow if count(reasons) == 0

premium := round(((input.coverage * 0.002) * plan_factor[input.plan]) * smoker_factor[smoker] * age_factor)

quote := {"allow": true, "coverage": input.coverage, "plan": input.plan, "premium": premium} if allow

quote := {"allow": false, "reasons": sort(reasons)} if not allow
