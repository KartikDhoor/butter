// Dashboard entry point
console.log("Taskflow monitor loaded");

function refreshTasks() {
  fetch("/api/tasks")
    .then(r => r.json())
    .then(data => console.log(data));
}
