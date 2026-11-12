import unittest

from app.workflows.employee_rag import EmployeeRAGWorkflow


class _UnusedVectorStore:
    def search_with_scores(self, *args, **kwargs):
        raise AssertionError("Sensitive requests must be rejected before retrieval")


class _Response:
    content = (
        "IT: 7 employees [1]\nFinance: 3 employees [2]\n"
        'BAR_CHART_JSON: {"title":"Employees by department",'
        '"unit":"employees","points":[{"label":"IT","value":7},'
        '{"label":"Finance","value":3}]}'
    )


class _ChartModel:
    def invoke(self, messages):
        return _Response()


class EmployeeRAGTests(unittest.TestCase):
    def test_skill_chart_merges_spacing_and_case_aliases(self):
        evidence = [
            {
                "citation_id": 1,
                "source_document": "Employee directory",
                "section": "Employee 1",
                "page": 0,
                "content": "Employee: One\nSkills: Power BI, Python",
                "score": 1.0,
            },
            {
                "citation_id": 2,
                "source_document": "Employee directory",
                "section": "Employee 2",
                "page": 0,
                "content": "Employee: Two\nSkills: PowerBi, python",
                "score": 1.0,
            },
        ]

        chart = EmployeeRAGWorkflow._employee_chart_from_evidence(
            "Show the most common skills as a bar chart", evidence
        )

        self.assertEqual(
            chart["points"],
            [
                {"label": "Power BI", "value": 2.0},
                {"label": "Python", "value": 2.0},
            ],
        )

    def test_location_chart_can_be_filtered_by_skill(self):
        evidence = [
            {
                "citation_id": index,
                "source_document": "Employee directory",
                "section": f"Employee {index}",
                "page": 0,
                "content": (
                    f"Employee: Person {index}\nDepartment: IT\nLocation: {location}\n"
                    f"Skills: {skills}"
                ),
                "score": 1.0,
            }
            for index, (location, skills) in enumerate(
                [
                    ("Pune", "Python, SQL"),
                    ("Pune", "JavaScript"),
                    ("Delhi", "Python"),
                    ("Kolkata", "Python, React"),
                ],
                start=1,
            )
        ]

        chart = EmployeeRAGWorkflow._employee_chart_from_evidence(
            "Chart Python-skilled employees by location", evidence
        )

        self.assertEqual(chart["_record_count"], 3)
        self.assertEqual(
            chart["points"],
            [
                {"label": "Pune", "value": 1.0},
                {"label": "Delhi", "value": 1.0},
                {"label": "Kolkata", "value": 1.0},
            ],
        )

    def test_salary_chart_honors_requested_location_grouping(self):
        evidence = [
            {
                "citation_id": index,
                "source_document": "Employee directory",
                "section": f"Employee {index}",
                "page": 0,
                "content": (
                    f"Employee: Person {index}\nDepartment: IT\nLocation: {location}\n"
                    f"Salary: {salary} LPA"
                ),
                "score": 1.0,
            }
            for index, (location, salary) in enumerate(
                [("Pune", 10), ("Pune", 14), ("Delhi", 8)], start=1
            )
        ]

        chart = EmployeeRAGWorkflow._employee_chart_from_evidence(
            "Create a salary bar chart by location", evidence
        )

        self.assertEqual(chart["title"], "Average salary by location")
        self.assertEqual(
            chart["points"],
            [
                {"label": "Delhi", "value": 8.0},
                {"label": "Pune", "value": 12.0},
            ],
        )

    def test_department_chart_counts_records_without_model_arithmetic(self):
        workflow = EmployeeRAGWorkflow(
            vector_store=_UnusedVectorStore(), chat_model=_ChartModel()
        )
        evidence = [
            {
                "citation_id": index,
                "source_document": "Employee directory",
                "section": f"Employee {index}",
                "page": 0,
                "content": f"Employee: Person {index}\nDepartment: {department}",
                "score": 1.0,
            }
            for index, department in enumerate(
                ["IT", "IT", "Finance", "Operations"], start=1
            )
        ]

        result = workflow._generate_answer(
            {"question": "Create a bar chart by department", "evidence": evidence}
        )

        self.assertEqual(
            result["chart"]["points"],
            [
                {"label": "IT", "value": 2.0},
                {"label": "Finance", "value": 1.0},
                {"label": "Operations", "value": 1.0},
            ],
        )

    def test_employee_chart_response_is_grounded_in_returned_citations(self):
        workflow = EmployeeRAGWorkflow(
            vector_store=_UnusedVectorStore(), chat_model=_ChartModel()
        )
        evidence = [
            {
                "citation_id": 1,
                "source_document": "Employee directory",
                "section": "IT employees",
                "page": 0,
                "content": "IT has 7 employees",
                "score": 1.0,
            },
            {
                "citation_id": 2,
                "source_document": "Employee directory",
                "section": "Finance employees",
                "page": 0,
                "content": "Finance has 3 employees",
                "score": 1.0,
            },
        ]

        result = workflow._generate_answer(
            {"question": "Show a bar chart by department", "evidence": evidence}
        )

        self.assertEqual(result["chart"]["citation_ids"], [1, 2])
        self.assertNotIn("BAR_CHART_JSON", result["answer"])

    def test_salary_question_without_hr_access_returns_employee_message(self):
        workflow = EmployeeRAGWorkflow(vector_store=_UnusedVectorStore())

        result = workflow.ask(
            "salary of all employees",
            filters={"include_sensitive": False},
        )

        self.assertEqual(result["citations"], [])
        self.assertIn("Compensation data is restricted", result["answer"])
        self.assertNotIn("policy documents", result["answer"])


if __name__ == "__main__":
    unittest.main()
